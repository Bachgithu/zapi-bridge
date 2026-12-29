import contextlib
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import zapi_bridge
from bridge import device, ed25519
from bridge.app import App
from bridge.security import Blocked
from bridge.transport import HttpTransport, TransportError

REQ = "frq_" + "a" * 16
AGENT = "msl_" + "k" * 32
READER = "hbr_" + "r" * 43
CONFIRM = "hct_" + "b" * 14 + "_" + "c" * 43


class Fake:
    def __init__(self, bound=None):
        self.bound, self.calls = bound, []

    def request(self, method, url, headers=None, body=None):
        self.calls.append((method, url, headers, body))
        key = body["device_public_key"]
        replaced = False
        if self.bound and self.bound != key:
            if not body.get("replace_device"):
                raise TransportError(409, device.ERRORS["device_mismatch"], "device_mismatch")
            replaced = True
        self.bound = key
        return {"token": CONFIRM if url.endswith("confirm-token") else READER, "device_replaced": replaced,
                "device": {"public_key": key, "rotations_left": 2}}


class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.rt = self.home / "runtime"

    def tearDown(self):
        self.tmp.cleanup()

    def test_key_is_private_and_stable(self):
        self.assertIsNone(device.Device.load(self.rt))
        d = device.Device.load(self.rt, create=True)
        f = self.rt / "device.seed"
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(device.Device.load(self.rt).public_key, d.public_key)
        self.assertNotIn(f.read_text(), repr(d))

    def test_damaged_key_is_refused(self):
        self.rt.mkdir()
        (self.rt / "device.seed").write_text("nope")
        with self.assertRaises(Blocked):
            device.Device.load(self.rt, create=True)

    def sent(self, t, method, url, token, body=None):
        with mock.patch.object(t.opener, "open", return_value=Resp(b"{}")) as o:
            t.request(method, url, headers={"Authorization": "Bearer " + token}, body=body)
        return o.call_args[0][0]

    def test_transport_signs_follower_requests(self):
        t = App(self.home).transport
        self.assertIsNone(self.sent(t, "GET", "https://hifas.app/v1/bridge/read", READER).get_header("X-device-signature"))
        d = device.Device.load(self.rt, create=True)
        for method, path, tok, body in (("GET", "/v1/bridge/read?service=s", READER, None),
                                        ("POST", "/v1/public-logs/x/entries/y/confirmations", CONFIRM, {"a": "ñ"})):
            r = self.sent(t, method, "https://hifas.app" + path, tok, body)
            msg = "\n".join(["hifas-device-v1", r.get_header("X-device-timestamp"), r.get_header("X-device-nonce"), method, path,
                             hashlib.sha256(r.data or b"").hexdigest(), hashlib.sha256(tok.encode()).hexdigest()])
            self.assertTrue(ed25519.verify(bytes.fromhex(d.public_key), msg.encode(), bytes.fromhex(r.get_header("X-device-signature"))))
        self.assertIsNone(self.sent(t, "GET", "https://hifas.app/v1/me", AGENT).get_header("X-device-signature"))
        self.assertIsNone(self.sent(t, "GET", "https://api.github.com/x", READER).get_header("X-device-signature"))

    def error(self, status, code):
        t = HttpTransport()
        url = "https://hifas.app/v1/bridge/read"
        raw = json.dumps({"error": {"code": code, "message": "SERVER TEXT"}}).encode()
        with mock.patch.object(t.opener, "open", side_effect=urllib.error.HTTPError(url, status, "x", {}, io.BytesIO(raw))):
            with self.assertRaises(TransportError) as cm:
                t.request("GET", url)
        return cm.exception

    def test_errors_are_explained_with_local_text(self):
        for status, code, word in ((401, "device_signature_required", "device link"), (401, "device_signature_invalid", "--replace"),
                                   (401, "device_timestamp_expired", "reloj"), (423, "follow_suspended", "suspendió")):
            e = self.error(status, code)
            self.assertEqual(e.code, code)
            self.assertIn(word, str(e))
            self.assertNotIn("SERVER TEXT", str(e))
        self.assertIsNone(self.error(401, "unauthorized").code)

    def test_link_stores_tokens_without_exposing_secrets(self):
        fake = Fake()
        app = App(self.home, transport=fake)
        out = device.link(app, REQ, AGENT, confirm=True)
        env = app.read_local_env()
        self.assertEqual(env["HIFAS_BRIDGE_READER_TOKEN"], READER)
        self.assertEqual(env["HIFAS_BRIDGE_CONFIRM_TOKEN"], CONFIRM)
        self.assertNotIn(AGENT, app.env_path.read_text())
        shown = json.dumps(out)
        for secret in (AGENT, READER, CONFIRM, (self.rt / "device.seed").read_text()):
            self.assertNotIn(secret, shown)
        self.assertEqual(fake.calls[0][2], {"Authorization": "Bearer " + AGENT})

    def test_relink_needs_replace(self):
        app = App(self.home, transport=Fake(bound="f" * 64))
        with self.assertRaises(Blocked) as cm:
            device.link(app, REQ, AGENT)
        self.assertIn("--replace", cm.exception.reason)
        self.assertTrue(device.link(app, REQ, AGENT, replace=True)["replaced"])

    def test_cli_show_prints_only_public_key(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(zapi_bridge.main(["--home", str(self.home), "device", "show"]), 0)
        self.assertEqual(list(json.loads(buf.getvalue())), ["device_public_key"])
        self.assertNotIn((self.rt / "device.seed").read_text(), buf.getvalue())


if __name__ == "__main__":
    unittest.main()
