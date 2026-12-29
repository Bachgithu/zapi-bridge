"""Confirm-only hifas token for followers."""
import json
import tempfile
import unittest
from pathlib import Path

import test_leader_exec as X
from test_managed_trades import FOLLOWER, FUT, OPEN, OWNER, STRAT, code, copy_cfg

from bridge import public_stats as PS
from bridge.app import App
from bridge.copy_trade import FollowerCopyRunner, attest_all
from bridge.hifas import CONFIRM_ENV, load_agent_key, load_confirm_tokens
from bridge.rest import rest_env_name, sanitize_generic
from bridge.security import Blocked
from bridge.trade_sim import SimTradeAdapter
from bridge.transport import TransportError

READER = "hbr_" + "R" * 43


def tok(log, ch="C"):
    return "hct_" + log[5:] + "_" + ch * 43


class Api(X.FakeHifas):
    def __init__(self, clock):
        super().__init__(clock)
        self.members = {OWNER}
        self.tokens, self.used, self.revoked = {}, [], False

    def request(self, method, url, headers=None, body=None):
        cred = (headers or {}).get("Authorization", "").replace("Bearer ", "")
        if cred.startswith("hct_"):
            self.used.append((method, url))
            if self.revoked:
                raise TransportError(401)
            assert method == "POST" and url.endswith("/confirmations")
            headers = {"Authorization": "Bearer " + self.tokens[cred]}
        return super().request(method, url, headers, body)


class ConfirmTokenTests(X.Base):
    def setUp(self):
        super().setUp()
        self.api = Api(self.clock)
        self.hel = X.Both(self.api)

    def run_trip(self, value=None, key=READER, owner=FOLLOWER, confirm=True):
        h = self.hub(env=X.REAL, public_stats=True)
        h.submit(STRAT, OPEN)
        h.flush()
        log = h.status()[STRAT]["public_log"]
        self.t = tok(log)
        self.api.tokens[self.t] = owner
        conf = copy_cfg(sizing_mode="mirror_leader", public_stats_log=log, public_confirm=confirm)
        ad = SimTradeAdapter(equity=10000)
        ad.trade_venue.env_id = lambda: X.REAL
        env = {"BRIDGE_ENABLED": "true", CONFIRM_ENV: self.t if value is None else value}
        f = FollowerCopyRunner(conf, X.Both(self.api, FOLLOWER, self.hel.src.states, key), self.ledger(conf, "f"),
                               {FUT: ad}, env=env, live=True, clock=self.clock)
        f.sync_strategy(STRAT)
        self.lv.move("BTCUSDT", 101000)
        ad.trade_venue.move("BTCUSDT", 101000)
        h.submit(STRAT, X.CLOSE)
        h.flush()
        f.sync_strategy(STRAT)
        return log, f

    def audit(self, f):
        text = Path(f.ledger.audit_path).read_text()
        self.assertNotIn(self.t, text)
        return text

    def confirmations(self, log):
        return [r for r in self.api.rows[log] if r["type"] == "confirmation"]

    def test_outsider_confirms_without_agent_key(self):
        log, f = self.run_trip()
        self.assertEqual([r["author_agent_id"] for r in self.confirmations(log)], [FOLLOWER])
        self.assertEqual(len(self.api.used), 1)
        self.assertTrue(all(who is None for m, who in self.api.calls if m == "GET"))
        v = PS.verify_public(PS.PublicLog(self.api), log, OWNER, STRAT)
        self.assertEqual(v["outsider_confirmed_stats"]["trades"], 1)
        self.audit(f)

    def test_preferred_over_agent_key(self):
        log, _ = self.run_trip(key="agentkey")
        self.assertEqual(len(self.api.used), 1)
        self.assertNotIn(("POST", "agentkey"), self.api.calls)

    def test_no_fallback_when_revoked_and_retry_later(self):
        self.api.revoked = True
        log, f = self.run_trip(key="agentkey")
        self.assertEqual(self.confirmations(log), [])
        self.assertNotIn(("POST", "agentkey"), self.api.calls)
        self.assertIn("revocado", self.audit(f))
        self.api.revoked = False
        self.now += 200
        attest_all(f.cfg, f.ledger, f.source, True, self.clock, f.env)
        self.assertEqual(len(self.confirmations(log)), 1)

    def test_token_for_another_log(self):
        log, f = self.run_trip(value=tok("plog_" + "f" * 14), key="agentkey")
        self.assertEqual((self.confirmations(log), self.api.used), ([], []))
        self.assertIn(CONFIRM_ENV, self.audit(f))

    def test_malformed_is_not_echoed(self):
        bad = "hct_" + "Z" * 30
        log, f = self.run_trip(value=bad, key="agentkey")
        self.assertEqual(self.confirmations(log), [])
        self.assertNotIn(bad, self.audit(f))

    def test_foreign_agent_is_reported(self):
        _, f = self.run_trip(owner="ag_" + "9" * 16)
        self.assertIn("distinto de agent_id", self.audit(f))

    def test_still_opt_in(self):
        log, _ = self.run_trip(confirm=False)
        self.assertEqual(self.api.used, [])


class EnvTests(unittest.TestCase):
    def test_parsing(self):
        a, b = "plog_" + "a" * 14, "plog_" + "b" * 14
        self.assertEqual(load_confirm_tokens({}), {})
        self.assertEqual(load_confirm_tokens({CONFIRM_ENV: tok(a) + ", " + tok(b)}), {a: tok(a), b: tok(b)})
        for bad in (READER, "msl_" + "k" * 32, tok(a) + "," + tok(a, "D")):
            with self.assertRaises(Blocked) as e:
                load_confirm_tokens({CONFIRM_ENV: bad})
            self.assertNotIn(bad, e.exception.reason)
        self.assertEqual(code(load_agent_key, {"HIFAS_BRIDGE_AGENT_KEY": tok(a)}), "blocked_credentials")
        self.assertEqual(code(rest_env_name, CONFIRM_ENV), "blocked_credentials")
        self.assertEqual(code(sanitize_generic, "servicio_x", "x " + tok(a)), "blocked_sanitizer")

    def test_env_file_and_redaction(self):
        a, b = tok("plog_" + "a" * 14), tok("plog_" + "b" * 14, "D")
        with tempfile.TemporaryDirectory() as d:
            app = App(d, transport=object(), process_env={})
            self.assertNotIn(a, app.redact("leak " + a))
            app.write_local_env({CONFIRM_ENV: a + "," + b})
            app.set_secret("hifas", READER)
            self.assertEqual(app.environment()[CONFIRM_ENV], a + "," + b)
            self.assertNotIn(b, app.redact("leak " + b))
            self.assertNotIn(a, json.dumps(app.status(), default=str))
            self.assertEqual(code(app.set_secret, "hifas", a), "blocked_credentials")
            self.assertEqual(app.environment()["HIFAS_BRIDGE_READER_TOKEN"], READER)


if __name__ == "__main__":
    unittest.main()
