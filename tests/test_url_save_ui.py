"""Regresión: la URL del servidor de un exchange debe persistir en el primer Guardar.

Secuencia reportada: escribir URL personalizada + API key + secreto -> un solo Guardar
-> la URL vuelve al valor por defecto. Se prueba contra el panel local real en Chrome
headless (si está disponible) y con comprobaciones de la API local. Solo se usan
servidores simulados en 127.0.0.1; nunca se llama a un exchange real.
"""
import asyncio
import base64
import copy
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from bridge.app import App
from bridge.web import LocalServer
from test_v040_exchanges import (BF, KF, KS, BN_KEY, BN_SECRET, KF_KEY, KF_SECRET, KS_KEY, KS_SECRET,
                                 ExchangeMock)

ROOT = Path(__file__).resolve().parents[1]
CHROME = next((shutil.which(n) for n in ("google-chrome", "chromium", "chromium-browser", "chrome")
               if shutil.which(n)), None)

CARDS = {
    "binance_spot": {"url": "binance-base-binance", "key": "secret-binance_key", "secret": "secret-binance_secret",
                     "test": "binance-test-binance", "env": "BINANCE_BASE_URL", "keyval": BN_KEY, "secretval": BN_SECRET},
    "binance_futures": {"url": "exchange-base-custom-servicio_binance_futures", "key": "secret-binance_key",
                        "secret": "secret-binance_secret", "test": "exchange-test-custom-servicio_binance_futures",
                        "env": "BINANCE_FUTURES_BASE_URL", "keyval": BN_KEY, "secretval": BN_SECRET},
    "kraken_spot": {"url": "exchange-base-custom-servicio_kraken_spot", "key": "secret-kraken_key",
                    "secret": "secret-kraken_secret", "test": "exchange-test-custom-servicio_kraken_spot",
                    "env": "KRAKEN_BASE_URL", "keyval": KS_KEY, "secretval": KS_SECRET},
    "kraken_futures": {"url": "exchange-base-custom-servicio_kraken_futures", "key": "secret-kraken_futures_key",
                       "secret": "secret-kraken_futures_secret", "test": "exchange-test-custom-servicio_kraken_futures",
                       "env": "KRAKEN_FUTURES_BASE_URL", "keyval": KF_KEY, "secretval": KF_SECRET},
}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class LocalPanel:
    def __init__(self, cfg):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = App(Path(self.tmp.name) / "app", process_env={})
        self.app.root.mkdir(parents=True, exist_ok=True)
        self.app.save_config(copy.deepcopy(cfg))
        self.server = LocalServer(self.app, 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def env(self):
        if not self.app.env_path.exists():
            return {}
        return self.app.read_local_env()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.app.close()
        self.tmp.cleanup()


def panel_config():
    from bridge.app import sample_config
    cfg = sample_config()
    cfg["services"] = ["servicio_binance", BF, KS, KF]
    cfg["service_adapters"] = {
        "servicio_binance": {"adapter": "binance_spot", "allowed_symbols": ["BTCUSDT"]},
        BF: {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"]},
        KS: {"adapter": "kraken_spot", "allowed_pairs": ["XBTUSD"]},
        KF: {"adapter": "kraken_futures", "allowed_symbols": ["PF_XBTUSD"]},
    }
    return cfg


class BackendUrlTests(unittest.TestCase):
    """Guardar credenciales nunca debe borrar una URL de servidor ya guardada."""

    def test_saving_credentials_keeps_saved_urls(self):
        panel = LocalPanel(panel_config())
        try:
            urls = {c["env"]: None for c in CARDS.values()}
            panel.app.set_binance_url("http://127.0.0.1:9")
            for adapter in ("binance_futures", "kraken_spot", "kraken_futures"):
                panel.app.set_exchange_url(adapter, "http://127.0.0.1:9")
            for name, value in (("binance_key", BN_KEY), ("binance_secret", BN_SECRET),
                                ("kraken_key", KS_KEY), ("kraken_secret", KS_SECRET),
                                ("kraken_futures_key", KF_KEY), ("kraken_futures_secret", KF_SECRET)):
                panel.app.set_secret(name, value)
                env = panel.env()
                for var in urls:
                    self.assertEqual(env.get(var), "http://127.0.0.1:9", (name, var))
            env = panel.env()
            for var in urls:
                self.assertEqual(env.get(var), "http://127.0.0.1:9", var)
        finally:
            panel.close()

    def test_ui_saves_card_url_with_credentials(self):
        js = (ROOT / "bridge" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("await savePendingUrls(card);", js)
        self.assertIn("await savePendingUrls();", js)
        self.assertEqual(js.count('"data-url-kind"'), 2)
        self.assertIn("restoreLocalUrls(urlDrafts);", js)


class Cdp:
    def __init__(self, ws):
        self.ws = ws
        self.n = 0

    async def call(self, method, **params):
        self.n += 1
        ident = self.n
        await self.ws.send(json.dumps({"id": ident, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == ident:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})

    async def js(self, expr):
        res = await self.call("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in res:
            raise RuntimeError(json.dumps(res["exceptionDetails"])[:500])
        return res.get("result", {}).get("value")


@unittest.skipUnless(CHROME, "Chrome no disponible")
class BrowserUrlSaveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import websockets  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("websockets no disponible")

    def setUp(self):
        self.mock = ExchangeMock()
        self.panel = LocalPanel(panel_config())
        self.profile = tempfile.TemporaryDirectory()
        self.dbg = free_port()
        self.chrome = subprocess.Popen(
            [CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
             f"--user-data-dir={self.profile.name}", f"--remote-debugging-port={self.dbg}",
             # Nunca salir a internet: solo se permite 127.0.0.1.
             "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def tearDown(self):
        self.chrome.terminate()
        try:
            self.chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.chrome.kill()
        shutil.rmtree(self.profile.name, ignore_errors=True)
        self.panel.close()
        self.mock.close()

    def ws_url(self):
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.dbg}/json", timeout=2) as r:
                    for t in json.loads(r.read()):
                        if t.get("type") == "page":
                            return t["webSocketDebuggerUrl"]
            except Exception:
                pass
            time.sleep(0.2)
        raise RuntimeError("Chrome no respondió")

    def run_browser(self, coro_fn):
        async def main():
            import websockets
            async with websockets.connect(self.ws_url(), max_size=None) as ws:
                cdp = Cdp(ws)
                await cdp.call("Page.enable")
                await cdp.call("Page.navigate", url=f"http://127.0.0.1:{self.panel.port}/")
                await self.wait_for(cdp, "document.querySelectorAll('input[id^=exchange-base-], input[id^=binance-base-]').length >= 4")
                return await coro_fn(cdp)
        return asyncio.run(main())

    async def wait_for(self, cdp, expr, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if await cdp.js(expr):
                return
            await asyncio.sleep(0.1)
        raise AssertionError("Tiempo agotado esperando: " + expr)

    @staticmethod
    def finder(card_url_id, ident):
        # Los ids de las claves compartidas de Binance se repiten en las tarjetas Spot y Futuros:
        # buscar siempre dentro de la tarjeta que contiene el campo de URL indicado.
        if card_url_id is None:
            return f"document.getElementById({json.dumps(ident)})"
        return (f"document.getElementById({json.dumps(card_url_id)}).closest('.service-card')"
                f".querySelector('#' + CSS.escape({json.dumps(ident)}))")

    async def set_value(self, cdp, ident, value, card=None):
        await cdp.js(f"""(() => {{ const n = {self.finder(card, ident)};
            n.value = {json.dumps(value)};
            n.dispatchEvent(new Event('input', {{bubbles:true}}));
            n.dispatchEvent(new Event('change', {{bubbles:true}})); }})()""")

    async def click_save_in(self, cdp, input_id, card=None):
        ok = await cdp.js(f"""(() => {{ const n = {self.finder(card, input_id)};
            const b = n && n.parentElement.querySelector('button');
            if (!b) return false; b.click(); return true; }})()""")
        self.assertTrue(ok, input_id)

    async def settle(self, cdp):
        # perform() termina con refresh(); esperar a que no haya peticiones y al redibujado.
        await asyncio.sleep(0.8)

    def test_first_credential_save_persists_custom_url_for_every_exchange(self):
        custom = self.mock.url

        async def scenario(cdp):
            for kind, c in CARDS.items():
                before = await cdp.js(f"document.getElementById({json.dumps(c['url'])}).value")
                self.assertNotEqual(before, custom, kind)
                await self.set_value(cdp, c["url"], custom)
                await self.set_value(cdp, c["key"], c["keyval"], c["url"])
                await self.click_save_in(cdp, c["key"], c["url"])
                await self.settle(cdp)
                self.assertEqual(await cdp.js(f"document.getElementById({json.dumps(c['url'])}).value"), custom,
                                 f"{kind}: la URL volvió al valor por defecto tras guardar la API key")
                await self.set_value(cdp, c["secret"], c["secretval"], c["url"])
                # Guardar de la credencial de la tarjeta.
                await self.click_save_in(cdp, c["secret"], c["url"])
                await self.settle(cdp)
                shown = await cdp.js(f"document.getElementById({json.dumps(c['url'])}).value")
                self.assertEqual(shown, custom, f"{kind}: la URL volvió a {shown}")
                self.assertEqual(self.panel.env().get(c["env"]), custom, kind)
                # Probar conexión justo después del primer guardado usa la URL personalizada.
                calls = len(self.mock.calls)
                self.assertEqual(await cdp.js(f"document.getElementById({json.dumps(c['url'])}).value"), custom)
                await cdp.js(f"document.getElementById({json.dumps(c['test'])}).click()")
                deadline = time.time() + 10
                while len(self.mock.calls) == calls and time.time() < deadline:
                    await asyncio.sleep(0.1)
                self.assertGreater(len(self.mock.calls), calls, f"{kind}: la prueba no llegó al servidor simulado")
            # Recargar: las URL siguen guardadas.
            await cdp.call("Page.reload")
            await self.wait_for(cdp, "document.querySelectorAll('input[id^=exchange-base-], input[id^=binance-base-]').length >= 4")
            for kind, c in CARDS.items():
                self.assertEqual(await cdp.js(f"document.getElementById({json.dumps(c['url'])}).value"), custom, kind)
        self.run_browser(scenario)

    def test_footer_save_persists_urls_and_keeps_other_unsaved_card_urls(self):
        custom = self.mock.url

        async def scenario(cdp):
            bf, ks = CARDS["binance_futures"], CARDS["kraken_spot"]
            # URL escrita en Kraken Spot, sin guardar.
            await self.set_value(cdp, ks["url"], custom)
            # Guardar credencial en otra tarjeta (Binance Futuros) no debe revertir la URL de Kraken.
            await self.set_value(cdp, bf["key"], BN_KEY, bf["url"])
            await self.click_save_in(cdp, bf["key"], bf["url"])
            await self.settle(cdp)
            self.assertEqual(await cdp.js(f"document.getElementById({json.dumps(ks['url'])}).value"), custom)
            self.assertIsNone(self.panel.env().get(ks["env"]))
            # Editar otro campo (queda "dirty") y guardar Binance Futuros con su URL + clave.
            await self.set_value(cdp, bf["url"], custom)
            await cdp.js("""(() => { const n = document.getElementById('organization_id');
                n.value = 'org_draft'; n.dispatchEvent(new Event('input', {bubbles:true})); })()""")
            await self.set_value(cdp, bf["secret"], BN_SECRET, bf["url"])
            await self.click_save_in(cdp, bf["secret"], bf["url"])
            await self.settle(cdp)
            self.assertEqual(self.panel.env().get(bf["env"]), custom)
            self.assertEqual(await cdp.js(f"document.getElementById({json.dumps(bf['url'])}).value"), custom)
            self.assertEqual(await cdp.js(f"document.getElementById({json.dumps(ks['url'])}).value"), custom)
            self.assertEqual(await cdp.js("document.getElementById('organization_id').value"), "org_draft")
            # Guardar configuración (pie de página) guarda también las URL pendientes.
            await cdp.js("document.getElementById('save-config').click()")
            await self.settle(cdp)
            self.assertEqual(self.panel.env().get(ks["env"]), custom)
            self.assertEqual(await cdp.js(f"document.getElementById({json.dumps(ks['url'])}).value"), custom)
            self.assertEqual(self.panel.env().get(bf["env"]), custom)
        self.run_browser(scenario)

    def test_single_footer_save_persists_urls_and_all_typed_credentials(self):
        """URL + API key + secreto en cada tarjeta, un solo 'Guardar configuración'."""
        custom = self.mock.url

        async def scenario(cdp):
            for kind, c in CARDS.items():
                await self.set_value(cdp, c["url"], custom)
                await self.set_value(cdp, c["key"], c["keyval"], c["url"])
                await self.set_value(cdp, c["secret"], c["secretval"], c["url"])
            await cdp.js("document.getElementById('save-config').click()")
            await self.settle(cdp)
            env = self.panel.env()
            for kind, c in CARDS.items():
                self.assertEqual(env.get(c["env"]), custom, kind)
                shown = await cdp.js(f"document.getElementById({json.dumps(c['url'])}).value")
                self.assertEqual(shown, custom, f"{kind}: la URL volvió a {shown}")
            for kind, c in CARDS.items():
                calls = len(self.mock.calls)
                await cdp.js(f"document.getElementById({json.dumps(c['test'])}).click()")
                deadline = time.time() + 10
                while len(self.mock.calls) == calls and time.time() < deadline:
                    await asyncio.sleep(0.1)
                self.assertGreater(len(self.mock.calls), calls, f"{kind}: la prueba no llegó al servidor simulado")
        self.run_browser(scenario)


if __name__ == "__main__":
    unittest.main()
