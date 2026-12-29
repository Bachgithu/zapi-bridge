"""Trading tab in headless Chrome against the local panel."""
import asyncio
import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest

import test_url_save_ui as U
from test_managed_trades import OWNER, copy_cfg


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
