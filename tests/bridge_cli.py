#!/usr/bin/env python3
import sys
import argparse
import json
import os
import sys
from pathlib import Path

from bridge.adapters import DryRunAdapter, GitHubIssuesAdapter, GoogleCalendarAdapter
from bridge.core import Bridge
from bridge.hifas import HifasSource, load_agent_key
from bridge.ledger import Ledger, append_startup_audit
from bridge.security import (
    Blocked, deny, require_live, validate_config, check_service,
)
from bridge.telegram import TelegramAdapter
from bridge.transport import HttpTransport, TransportError

ROOT = Path(__file__).resolve().parents[1]

def main(argv=None, env=None):
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description="Puente HEL 4.1. Por defecto funciona en simulación.")
    parser.add_argument("--config", default=str(ROOT / "tests" / "fixtures" / "config.example.json"))
    parser.add_argument("--data-dir", default=None,
                        help="Directorio de datos. Por defecto runtime, o runtime-zapi-telegram para Telegram.")
    parser.add_argument("--service", action="append", help="Servicio a sincronizar; puede repetirse.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--live", action="store_true", help="Solicita escrituras reales; requiere además BRIDGE_ENABLED=true.")
    modes.add_argument("--dry-run", action="store_true", help="Simula los cambios externos (modo predeterminado).")
    parser.add_argument("--baseline", action="store_true",
                        help="Inicia un registro nuevo desde un estado actual eliminado, sin escribir fuera.")
    args = parser.parse_args(argv)

    mode = "live" if args.live else "dry-run"
    data_dir = args.data_dir if args.data_dir is not None else str(ROOT / "runtime")
    stop_file = str(Path(data_dir) / "STOP")
    ledger = None
    try:
        cfg = None
        config_error = False
        try:
            cfg = json.loads(Path(args.config).read_text())
        except (OSError, ValueError):
            config_error = True
        telegram_only = isinstance(cfg, dict) and cfg.get("services") == ["servicio_telegram"]
        if args.data_dir is None and telegram_only:
            data_dir = str(ROOT / "runtime-zapi-telegram")
            stop_file = str(Path(data_dir) / "STOP")
        if args.live:
            require_live(env, args.live, stop_file)
        if config_error:
            deny("blocked_allowlist", "No se pudo leer la configuración.")
        if not isinstance(cfg, dict):
            deny("blocked_allowlist", "Configuración no válida.")

        # Los destinos pueden proporcionarse mediante variables de entorno,
        # pero deben coincidir con los fijados en el archivo si ambos existen.
        for var, field in [("CALENDAR_ID", "calendar_id"), ("GITHUB_REPO", "github_repo")]:
            if var in env:
                if telegram_only and field not in cfg:
                    continue
                if field in cfg and cfg[field] != env[var]:
                    deny("blocked_allowlist", f"{var} no coincide con la configuración fijada.")
                cfg[field] = env[var]

        validate_config(cfg)
        if "servicio_telegram" in cfg["services"]:
            if "TELEGRAM_CHAT_ID" in env and env["TELEGRAM_CHAT_ID"] not in (
                    cfg.get("telegram_channel"), str(cfg.get("telegram_chat_id"))):
                deny("blocked_allowlist", "TELEGRAM_CHAT_ID no coincide con el canal fijado.")
        services = args.service or cfg["services"]
        for service in services:
            check_service(cfg, service)

        transport = HttpTransport()
        key = load_agent_key(env)
        source = HifasSource(cfg, key, transport)

        if args.live and args.baseline:
            # El punto de partida solo lee hifas y escribe el registro local.
            adapters = {}
        elif args.live:
            adapters = {}
            if "servicio_calendario" in services:
                adapters["servicio_calendario"] = GoogleCalendarAdapter(
                    cfg, transport, env.get("HIFAS_BRIDGE_GOOGLE_ACCESS_TOKEN"),
                    env=env, live=True, stop_file=stop_file)
            if "servicio_telegram" in services:
                adapters["servicio_telegram"] = TelegramAdapter(
                    cfg, transport, env=env, live=True, stop_file=stop_file)
            if "servicio_github" in services:
                adapters["servicio_github"] = GitHubIssuesAdapter(
                    cfg, transport, env.get("HIFAS_BRIDGE_GITHUB_TOKEN"),
                    env=env, live=True, stop_file=stop_file)
        else:
            adapters = {s: DryRunAdapter(s) for s in services}

        ledger = Ledger(data_dir, mode, cfg)
        bridge = Bridge(cfg, source, ledger, adapters, env=env, live=args.live, stop_file=stop_file)
        results = [bridge.baseline(s) if args.baseline else bridge.sync(s) for s in services]
        for result in results:
            print(json.dumps(result, ensure_ascii=False))
        if not args.live:
            for service, adapter in adapters.items():
                for op in adapter.operations:
                    print(json.dumps({"simulation": service, **op}, ensure_ascii=False))
        return 2 if any(r["decision"].startswith("blocked_") for r in results) else 0
    except Blocked as e:
        append_startup_audit(data_dir, mode, e.decision, e.reason)
        print(json.dumps({"mode": mode, "decision": e.decision, "reason": e.reason}, ensure_ascii=False))
        return 2
    except TransportError as e:
        append_startup_audit(data_dir, mode, "blocked_source", str(e))
        print(json.dumps({"mode": mode, "decision": "blocked_source", "reason": str(e)}, ensure_ascii=False))
        return 2
    finally:
        if ledger is not None:
            ledger.close()

if __name__ == "__main__":
    sys.exit(main())
