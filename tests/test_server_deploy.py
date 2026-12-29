import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bridge.bind import bind_host
from bridge.web import LocalServer


class BindTests(unittest.TestCase):
    def test_default_is_loopback(self):
        self.assertEqual(bind_host({}), "127.0.0.1")
        self.assertEqual(bind_host({"ZAPI_BIND": ""}), "127.0.0.1")
        self.assertEqual(bind_host({"ZAPI_BIND": "0.0.0.0"}), "0.0.0.0")

    def test_other_values_refused(self):
        for bad in ("localhost", "::", "192.168.1.5", "0.0.0.0 "):
            if bad.strip() == "0.0.0.0":
                continue
            with self.assertRaises(ValueError):
                bind_host({"ZAPI_BIND": bad})

    def test_panel_default_loopback_and_explicit_host(self):
        from bridge.app import App
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.pop("ZAPI_BIND", None)
            try:
                s = LocalServer(App(d), 0)
                self.assertEqual(s.server_address[0], "127.0.0.1")
                s.server_close()
                s = LocalServer(App(d), 0, "0.0.0.0")
                self.assertEqual(s.server_address[0], "0.0.0.0")
                s.server_close()
            finally:
                if old is not None:
                    os.environ["ZAPI_BIND"] = old

    def test_cli_refuses_bad_bind(self):
        env = dict(os.environ, ZAPI_BIND="10.0.0.1")
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, str(ROOT / "zapi_bridge.py"), "--home", d, "status"],
                               capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(r.returncode, 2)
        self.assertIn("ZAPI_BIND", r.stderr)

    def test_ui_dry_run_needs_watch(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, str(ROOT / "zapi_bridge.py"), "--home", d, "ui",
                                "--dry-run", "--no-browser"], capture_output=True, text=True, timeout=20)
        self.assertNotEqual(r.returncode, 0)


class DeployFilesTests(unittest.TestCase):
    def test_dockerignore_excludes_secrets(self):
        text = (ROOT / ".dockerignore").read_text()
        for pat in (".env", "config.local.json", "runtime*/", "data/"):
            self.assertIn(pat, text.split())

    def test_dockerfile_non_root_and_data_home(self):
        text = (ROOT / "Dockerfile").read_text()
        self.assertIn("\nUSER zapi\n", text)
        self.assertIn('"--home", "/data"', text)
        self.assertIn("HEALTHCHECK", text)

    def test_compose_binds_localhost_only(self):
        text = (ROOT / "docker-compose.yml").read_text()
        import re
        published = re.findall(r'^\s+- "([^"]+:\d+:\d+)"', text, re.M)
        self.assertTrue(published)
        for p in published:
            self.assertTrue(p.startswith("127.0.0.1:"), p)
        self.assertIn("restart: unless-stopped", text)
        self.assertIn("./data:/data", text)

    def test_release_includes_deploy_files(self):
        import package_release
        names = {p.relative_to(ROOT).as_posix() for p in package_release.files()}
        for n in ("Dockerfile", ".dockerignore", "docker-compose.yml", "Caddyfile",
                  "deploy/zapi-bridge.service", "docs/VPS_DEPLOY.md", "docs/VPS_DEPLOY.es.md"):
            self.assertIn(n, names)


if __name__ == "__main__":
    unittest.main()
