#!/usr/bin/env sh
cd -- "$(dirname -- "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then
  exec python3 zapi_bridge.py ui "$@"
elif command -v python >/dev/null 2>&1; then
  exec python zapi_bridge.py ui "$@"
else
  echo "Instala Python 3.10 o superior / Install Python 3.10 or later: https://www.python.org/downloads/"
  exit 1
fi
