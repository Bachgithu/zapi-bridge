"""Trading tab in headless Chrome against the local panel."""
import asyncio
import importlib.util
import json
import shutil
import time
import subprocess
import tempfile
import unittest

import test_url_save_ui as U
from bridge import trade_spec as T
from test_managed_trades import OWNER, STRAT, TRADER, copy_cfg


@unittest.skipUnless(U.CHROME, "Chrome no disponible")
@unittest.skipUnless(importlib.util.find_spec("websockets"), "websockets no disponible")
class TradingUITests(unittest.TestCase):

    def run_browser(self, fn):
        async def main():
            import websockets
            async with websockets.connect(self.ws_url(), max_size=None) as ws:
                cdp = U.Cdp(ws)
                await cdp.call("Page.enable")
                await cdp.call("Page.navigate", url=f"http://127.0.0.1:{self.panel.port}/")
                await self.wait_for(cdp, "!!document.getElementById('tr-psave')")
                return await fn(cdp)
        return asyncio.run(main())
    ws_url = U.BrowserUrlSaveTests.ws_url
    wait_for = U.BrowserUrlSaveTests.wait_for
    set_value = U.BrowserUrlSaveTests.set_value
    finder = staticmethod(U.BrowserUrlSaveTests.finder)

    def setUp(self):
        self.panel = U.LocalPanel(copy_cfg())
        self.profile = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dbg = U.free_port()
        self.chrome = subprocess.Popen([U.CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
                                        f"--user-data-dir={self.profile.name}", f"--remote-debugging-port={self.dbg}",
                                        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def tearDown(self):
        self.chrome.kill()
        self.chrome.wait()
        shutil.rmtree(self.profile.name, ignore_errors=True)
        self.panel.close()

    def test_profile_guards_and_builder(self):
        app = self.panel.app

        async def until(fn):
            for _ in range(50):
                if fn():
                    return
                await asyncio.sleep(0.1)
            self.fail(await cdp_.js("document.getElementById('notice').textContent"))
        cdp_ = None

        async def go(cdp):
            nonlocal cdp_
            cdp_ = cdp
            click = lambda sel: cdp.js(f"document.querySelector({json.dumps(sel)}).click()")
            text = lambda: cdp.js("document.getElementById('tab-trading').innerText")
            fill = lambda k, v: self.set_value(cdp, k, v)
            await click('[data-lang="en"]')
            await click('[data-tab="trading"]')
            await self.wait_for(cdp, "!!document.querySelector('#tr-caps table')")
            self.assertIn("Trading profiles", await text())
            self.assertIn("Save Copy Trading", await text())
            await fill("tr-pkey", OWNER)
            await fill("tr-p-margin_mode", "isolated")
            await fill("tr-p-trigger_type", "mark")
            await fill("tr-p-tp_split", "60,40")
            await fill("tr-p-auto_breakeven", "1")
            await click("#tr-psave")
            await until(lambda: "trading_profiles" in app.load_config())
            self.assertEqual(app.load_config()["trading_profiles"][OWNER],
                             {"margin_mode": "isolated", "trigger_type": "mark", "tp_split": ["60", "40"], "auto_breakeven": 1})
            await self.wait_for(cdp, f"!!document.getElementById('tr-pick-{OWNER}')")
            await fill("tr-g-allowed_margin_modes", "isolated")
            await fill("tr-g-require_stop_loss", "true")
            await click("#tr-gsave")
            strat = lambda: app.load_config()["copy_trading"]["strategies"]["servicio_strat"]
            await until(lambda: strat().get("allowed_margin_modes") == ["isolated"])
            self.assertEqual(strat()["max_risk_pct"], 3)
            await asyncio.sleep(0.5)
            for k, v in (("tr-w-trader", OWNER), ("tr-o-symbol", "BTCUSDT"), ("tr-o-stop_loss", "98"),
                         ("tr-o-take_profits", "102,104"), ("tr-o-risk_pct", "1"), ("tr-o-trigger_type", "last")):
                await fill(k, v)
            await click("#tr-build")
            await self.wait_for(cdp, "!!document.getElementById('tr-record')")
            rec = await cdp.js("document.getElementById('tr-record').textContent")
            self.assertIn("tp=102:60,104:40", rec)
            self.assertIn("mm=i", rec)
            self.assertIn("w=l", rec)
            await fill("tr-o-action", "move_stop")
            await fill("tr-o-ref", "t1")
            await fill("tr-o-stop_loss", "breakeven")
            await click("#tr-build")
            await self.wait_for(cdp, "!!document.getElementById('tr-record')")
            self.assertEqual(await cdp.js("document.getElementById('tr-record').textContent"), "zt1;s;sl=be;i=t1")
            await click('[data-lang="es"]')
            self.assertIn("Perfiles de trading", await text())
        self.run_browser(go)

    def test_more_exchanges_offered(self):
        async def go(cdp):
            # v0.5.0: Bybit, KuCoin and Coinbase are shown as "coming soon", without credential fields.
            await self.wait_for(cdp, "document.querySelectorAll('#exchange-grid article').length >= 7")
            text = await cdp.js("document.getElementById('exchange-grid').textContent")
            self.assertIn("Coming soon", text) if "Coming soon" in text else self.assertIn("Próximamente", text)
            self.assertFalse(await cdp.js("!!document.getElementById('secret-coinbase_secret')"))
            self.assertFalse(await cdp.js("!!document.getElementById('secret-kucoin_passphrase')"))
            self.assertTrue(await cdp.js("document.getElementById('enable-custom-servicio_coinbase_spot').disabled"))
            c = json.loads(await cdp.js("JSON.stringify(collect())"))
            self.assertNotIn("servicio_coinbase_spot", c["service_adapters"])
            self.panel.app.save_config(c)
            out = await cdp.js("""(() => { const b = document.createElement('div');
              showExchangeAccount(b, 'bybit_spot', {ok:true, can_trade:true, dangerous:['Wallet.Withdraw'],
                warnings:['DANGER'], balances:[{asset:'USDT', balance:'5', available:'5'}]});
              return b.className + b.textContent; })()""")
            self.assertIn("bad", out)
            self.assertIn("USDT: 5", out)
        self.run_browser(go)

    def test_limit_risk_disclosure_and_default_expiry(self):
        app = self.panel.app
        c = app.load_config()
        ct = c.pop("copy_trading")
        c["services"].remove(STRAT)
        c["watch_interval"] = 10
        c["trading_profiles"] = {
            STRAT: {"entry_type": "LIMIT", "trigger_type": "last"},
            TRADER: {"entry_type": "MARKET", "trigger_type": "last"}}
        app.save_config(c)
        app.save_copy_trading(None)

        async def go(cdp):
            click = lambda sel: cdp.js(f"document.querySelector({json.dumps(sel)}).click()")
            fill = lambda k, v: self.set_value(cdp, k, v)
            visible = lambda i: cdp.js(
                f"(() => {{const n=document.getElementById({json.dumps(i)}); return !!n && n.getClientRects().length>0 && getComputedStyle(n).visibility!=='hidden';}})()")
            text = lambda i: cdp.js(f"document.getElementById({json.dumps(i)}).textContent")
            await click('[data-lang="en"]')
            await click('[data-tab="trading"]')
            await self.wait_for(cdp, "!!document.getElementById('tr-order-risk')")

            # Follower sees the warning before there is any subscription to save.
            self.assertIsNone(app.load_config().get("copy_trading"))
            self.assertTrue(await visible("tr-copy-risk"))
            self.assertTrue(await cdp.js(
                "!!(document.getElementById('tr-copy-risk').compareDocumentPosition(document.getElementById('save-copy-trading')) & Node.DOCUMENT_POSITION_FOLLOWING)"))

            await fill("tr-o-type", "MARKET")
            self.assertFalse(await visible("tr-order-risk"))
            await fill("tr-o-type", "LIMIT")
            self.assertTrue(await visible("tr-order-risk"))

            for language, phrase, market in (("en", "without a stop loss for up to 10 s", "Market entries get their SL immediately"),
                                             ("es", "sin stop loss durante hasta 10 s", "Las entradas de mercado reciben el SL de inmediato")):
                await click(f'[data-lang="{language}"]')
                await fill("tr-o-type", "LIMIT")
                for ident in ("tr-order-risk", "tr-copy-risk", "tr-profile-risk"):
                    self.assertTrue(await visible(ident), (language, ident))
                    self.assertIn(phrase, await text(ident))
                    self.assertIn(market, await text(ident))

            await click('[data-lang="en"]')
            # Inherited profiles and price-inferred limit orders also warn.
            await fill("tr-o-type", "")
            await fill("tr-w-trader", "")
            self.assertFalse(await visible("tr-order-risk"))
            await fill("tr-o-price", "99000")
            self.assertTrue(await visible("tr-order-risk"))
            await fill("tr-o-price", "")
            await fill("tr-w-strategy", STRAT)
            self.assertTrue(await visible("tr-order-risk"))
            await fill("tr-w-trader", TRADER)
            self.assertFalse(await visible("tr-order-risk"))
            await fill("tr-w-trader", "")

            self.assertEqual(await cdp.js("document.getElementById('tr-o-ttl').value"), "30")
            for k, v in (("tr-o-symbol", "BTCUSDT"), ("tr-o-price", "99000"), ("tr-o-stop_loss", "98000"),
                         ("tr-o-risk_pct", "1")):
                await fill(k, v)
            before = int(time.time())
            await fill("tr-o-ttl", "")
            await click("#tr-build")
            await self.wait_for(cdp, "!!document.getElementById('tr-record')")
            record = T.parse(await text("tr-record"))
            self.assertGreaterEqual(record["expires_at"], before + 1800)
            self.assertLessEqual(record["expires_at"], int(time.time()) + 1800)
            self.assertTrue(await visible("tr-record-risk"))

            await fill("tr-o-ttl", "0")
            await click("#tr-build")
            await asyncio.sleep(0.3)
            self.assertFalse(await cdp.js("!!document.getElementById('tr-record')"))

            await fill("tr-o-action", "close")
            self.assertFalse(await visible("tr-order-risk"))
            await fill("tr-o-action", "modify_entry")
            self.assertTrue(await visible("tr-order-risk"))
            await fill("tr-o-action", "open")
            self.assertEqual(await cdp.js("document.getElementById('tr-o-ttl').value"), "30")

            # Changing the interval updates every warning without losing a draft.
            await fill("tr-o-type", "LIMIT")
            await fill("copy-trading-json", json.dumps(ct))
            await click('[data-tab="control"]')
            await fill("interval", "60")
            await self.wait_for(cdp, "document.getElementById('tr-copy-risk').textContent.includes('60 s')")
            self.assertEqual(app.load_config()["watch_interval"], 60)
            await click('[data-tab="trading"]')
            for ident in ("tr-order-risk", "tr-copy-risk", "tr-profile-risk"):
                self.assertIn("up to 60 s", await text(ident))

            # Importing a follower configuration shows the same disclosure first.
            await click('[data-tab="hifas"]')
            self.assertFalse(await visible("import-copy-risk"))
            await fill("import-json", json.dumps({"copy_trading": ct}))
            self.assertTrue(await visible("import-copy-risk"))
            self.assertIn("up to 60 s", await text("import-copy-risk"))
            await fill("import-json", "{}")
            self.assertFalse(await visible("import-copy-risk"))
        self.run_browser(go)

    def test_exchanges_tab_and_copy_controls(self):
        app = self.panel.app
        c = app.load_config()
        c["service_adapters"]["servicio_kraken_spot"] = app.example()["service_adapters"]["servicio_kraken_spot"]
        app.save_config(c)

        async def go(cdp):
            click = lambda sel: cdp.js(f"document.querySelector({json.dumps(sel)}).click()")
            text = lambda i: cdp.js(f"document.getElementById({json.dumps(i)}).innerText")
            await click('[data-lang="en"]')
            await click('[data-tab="exchanges"]')
            x, s = await text("exchange-grid"), await cdp.js("document.getElementById('service-grid').textContent")
            for name in ("Binance", "Kraken"):
                self.assertIn(name, x)
                self.assertNotIn(name, s)
            for name in ("Telegram", "GitHub"):
                self.assertIn(name, s)
                self.assertNotIn(name, x)
            for name in ("Bybit", "KuCoin", "Coinbase"):
                self.assertIn(name, x)
            await click('[data-tab="trading"]')
            i = f"{STRAT}-follower_self"
            await self.wait_for(cdp, f"!!document.getElementById('cc-stop-{i}')")
            self.assertIn("Stop copying", await text("cc-root"))
            await click(f"#cc-stop-{i}")
            await self.wait_for(cdp, f"!!document.getElementById('cc-close-{i}')")
            await click(f"#cc-new-{i}")
            await self.wait_for(cdp, f"!!document.getElementById('cc-resume-{i}')")
            self.assertEqual(app.copy_overview()["copies"][0]["stopped"]["mode"], "new_entries")
            await click(f"#cc-resume-{i}")
            await self.wait_for(cdp, f"!!document.getElementById('cc-stop-{i}')")
            await self.set_value(cdp, "tr-g-sizing_mode", "mirror_leader")
            await self.set_value(cdp, "tr-g-slippage_policy", "limit")
            await click("#tr-gsave")
            for _ in range(50):
                if app.load_config()["copy_trading"]["strategies"][STRAT]["sizing_mode"] == "mirror_leader":
                    break
                await asyncio.sleep(0.1)
            self.assertEqual(app.load_config()["copy_trading"]["strategies"][STRAT]["slippage_policy"], "limit")
            await asyncio.sleep(0.5)
            for k, v in (("ld-key", "servicio_mine"), ("ld-tradingview", "true"), ("ld-daily_max_loss_pct", "3")):
                await self.set_value(cdp, k, v)
            await click("#ld-save")
            await self.wait_for(cdp, "!!document.getElementById('ld-key-tradingview-servicio_mine')")
            self.assertEqual(app.load_config()["leader"]["tradingview_port"], 8789)
            await click("#ld-key-tradingview-servicio_mine")
            await self.wait_for(cdp, "!!document.getElementById('ld-out')")
            await click('[data-lang="es"]')
            self.assertIn("Dejar de copiar", await text("cc-root"))
        self.run_browser(go)


if __name__ == "__main__":
    unittest.main()
