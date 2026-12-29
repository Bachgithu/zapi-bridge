import io
import unittest
import urllib.error
from unittest import mock

from bridge.transport import HttpTransport, TransportError


class Geo451Tests(unittest.TestCase):
    def call(self, url, code):
        t = HttpTransport()
        err = urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b"{}"))
        with mock.patch.object(t.opener, "open", side_effect=err):
            with self.assertRaises(TransportError) as cm:
                t.request("GET", url)
        return cm.exception

    def test_hifas_451_is_explained(self):
        e = self.call("https://hifas.app/v1/bridge/read", 451)
        self.assertEqual(e.status, 451)
        self.assertIn("país", str(e))
        self.assertIn("copy trading", str(e))

    def test_other_errors_keep_generic_message(self):
        self.assertNotIn("país", str(self.call("https://hifas.app/v1/bridge/read", 403)))


if __name__ == "__main__":
    unittest.main()
