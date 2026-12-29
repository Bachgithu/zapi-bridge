"""History ring: default of 8 slots and tolerance between leader and follower settings."""
import io
import unittest
import urllib.error
from unittest import mock

from test_leader_copy import Case, lead_cfg
from test_managed_trades import OPEN, STRAT, code, copy_cfg

from bridge import copy_trade as C
from bridge import trade_router as R
from bridge import trade_spec as T
from bridge.security import validate_config
from bridge.trade_engine import Store
from bridge.transport import HttpTransport, TransportError


class HistoryTests(Case):
    def publish(self, rev, slots, event=None):
        rec = T.encode(event or OPEN)
        if slots:
            self.hel.write_key(R.history_key(STRAT, rev, slots), f"t{rev}", rec, rev - 1)
        self.hel.write_key(STRAT, f"t{rev}", rec, rev - 1)

    def missed(self, last, slots=8, adaptive=True):
        led = self.ledger(copy_cfg(), f"m{last}{slots}{adaptive}")
        Store(led).meta("rev:" + STRAT, last)
        return [m["revision"] for m in R.missed_events(self.hel, led, STRAT, self.hel.read(STRAT), slots, adaptive=adaptive)]

    def test_default_is_the_maximum(self):
        self.assertEqual(C.DEFAULT_HISTORY, 8)
        self.assertEqual(C.check_history({}, "x"), R.MAX_HISTORY)
        self.assertEqual(code(validate_config, copy_cfg(history_slots=9)), "blocked_allowlist")
        validate_config(lead_cfg(history_slots=0))

    def test_leader_writes_to_eight_slot_ring(self):
        for r in range(1, 6):
            self.publish(r, 0)
        h = self.hub()
        h.submit(STRAT, OPEN)
        h.flush()
        self.assertEqual(self.hel.read(STRAT + "__h6")["revision"], 6)
        self.assertIsNone(self.hel.read(STRAT + "__h0"))

    def test_leader_explicit_setting_is_kept(self):
        h = self.hub(history_slots=0)
        h.submit(STRAT, OPEN)
        h.flush()
        self.assertEqual(list(self.hel.src.states), [STRAT])

    def test_recovers_seven_older_events(self):
        for r in range(1, 13):
            self.publish(r, 8)
        self.assertEqual(self.missed(1), [5, 6, 7, 8, 9, 10, 11])

    def test_follows_a_leader_with_another_ring_size(self):
        for size in (3, 5):
            self.hel.src.states.clear()
            for r in range(1, 11):
                self.publish(r, size)
            want = list(range(11 - size, 10))
            self.assertEqual(self.missed(1, 8), want)
            self.assertEqual(self.missed(1, 2), want)
            self.assertEqual(self.missed(1, 0), [])

    def test_mixed_ring_after_leader_upgrade(self):
        for r in range(1, 6):
            self.publish(r, 3)
        for r in range(6, 9):
            self.publish(r, 8)
        self.assertEqual(self.missed(3), [4, 5, 6, 7])

    def test_each_slot_is_read_once(self):
        for r in range(1, 11):
            self.publish(r, 0)
        calls, orig = [], self.hel.read
        self.hel.read_key = lambda k: calls.append(k) or orig(k)
        self.assertEqual(self.missed(1), [])
        self.assertEqual(len(calls), len(set(calls)))
        self.assertLessEqual(len(calls), 8)

    def test_default_follower_recovers_close_from_legacy_leader(self):
        h, f = self.hub(daily_max_loss_pct=1.5, history_slots=3), self.follower()
        h.submit(STRAT, OPEN)
        h.flush()
        f.sync_strategy(STRAT)
        h.submit(STRAT, {"action": "close", "symbol": "BTCUSDT", "close_pct": 100, "price": 98000})
        h.flush()
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "copy_halted")
        self.assertEqual(f.v.position("BTCUSDT"), 0)


class AccessMessageTests(unittest.TestCase):
    def err(self, status, url="https://hifas.app/v1/bridge/read?service=servicio_a"):
        t = HttpTransport()
        with mock.patch.object(t.opener, "open", side_effect=urllib.error.HTTPError(url, status, "x", {}, io.BytesIO(b"{}"))):
            with self.assertRaises(TransportError) as cm:
                t.request("GET", url)
        return str(cm.exception)

    def test_terms_and_payment_are_explained(self):
        self.assertIn("términos", self.err(428))
        self.assertIn("suscripción", self.err(402))
        self.assertNotIn("suscripción", self.err(402, "https://hifas.app/v1/places/x/use"))


if __name__ == "__main__":
    unittest.main()
