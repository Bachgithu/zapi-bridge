#!/usr/bin/env python3
"""Crea un ZIP de distribución solo con archivos del programa."""
import argparse
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOP = (".gitignore", "LICENSE", "README.md", "CHANGELOG.md", "config.example.json", "package_release.py",
       "start-mac-linux.sh", "start-mac.command", "start-windows.bat", "zapi_bridge.py",
       "Dockerfile", ".dockerignore", "docker-compose.yml", "Caddyfile")
DEPLOY = ("deploy/zapi-bridge.service",)
SECRET = re.compile(
    rb"(?:hbr_[A-Za-z0-9_-]{43}|hct_[a-f0-9]{14}_[A-Za-z0-9_-]{43}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    rb"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)")

def files():
    selected = [ROOT / name for name in TOP]
    for folder in ("bridge", "tests", "docs"):
        if (ROOT / folder).is_symlink():
            continue
        for path in sorted((ROOT / folder).rglob("*")):
            rel = path.relative_to(ROOT)
            if not path.is_file() or path.is_symlink():
                continue
            if any(part.startswith(".") or part == "__pycache__" or part.startswith("runtime")
                   for part in rel.parts):
                continue
            if any((ROOT / parent).is_symlink() for parent in rel.parents):
                continue
            if folder == "docs":
                if path.suffix == ".md":
                    selected.append(path)
            elif path.suffix in (".py", ".js", ".css", ".html") or (
                    path.suffix == ".json" and rel.parts[:2] == ("tests", "fixtures")):
                selected.append(path)
    selected += [ROOT / name for name in DEPLOY if (ROOT / name).is_file()]
    return sorted(selected)

def build(output):
    output = Path(output).resolve()
    selected = files()
    for path in selected:
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f"Archivo no válido: {path.name}")
        if SECRET.search(path.read_bytes()):
            raise SystemExit(f"Posible credencial en: {path.relative_to(ROOT)}")
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        for path in selected:
            z.write(path, Path("zapi-bridge") / path.relative_to(ROOT))
    return output

if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(ROOT))
    from bridge import __version__
    parser = argparse.ArgumentParser(description="Empaquetar ZAPI Bridge")
    parser.add_argument("output", nargs="?", default=str(ROOT.parent / f"zapi-bridge-v{__version__}.zip"))
    args = parser.parse_args()
    print(build(args.output))
