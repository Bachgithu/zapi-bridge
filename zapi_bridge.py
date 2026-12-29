#!/usr/bin/env python3
import argparse
import json
import signal
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit("ZAPI Bridge requiere Python 3.10 o superior. / ZAPI Bridge requires Python 3.10 or later.")

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bridge.app import App, VERSION, validate_interval
from bridge.security import Blocked

def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)

def log(message):
    print(datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S") + "  " + message, flush=True)

def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass
    parser = argparse.ArgumentParser(description="ZAPI Bridge 0.5.0 — puente local para hifas.")
    parser.add_argument("--home", default=str(ROOT), help="Carpeta de configuración y datos locales.")
    parser.add_argument("--version", action="version", version="ZAPI Bridge " + VERSION)
    sub = parser.add_subparsers(dest="command")

    ui = sub.add_parser("ui", help="Abre el panel local.")
    ui.add_argument("--port", type=int, default=8787)
    ui.add_argument("--no-browser", action="store_true")
    ui.add_argument("--watch", action="store_true",
                    help="Inicia la vigilancia al arrancar (servidores sin panel abierto).")
    ui.add_argument("--dry-run", action="store_true",
                    help="Con --watch: simula en vez de ejecutar.", dest="ui_dry_run")

    def execution(p):
        modes = p.add_mutually_exclusive_group()
        modes.add_argument("--live", action="store_true", help="Ejecuta cambios reales.")
        modes.add_argument("--dry-run", action="store_true", help="Simula (predeterminado).")

    run = sub.add_parser("run", help="Ejecuta una sincronización.")
    execution(run)
    run.add_argument("--watch", action="store_true", help="Repite continuamente.")
    run.add_argument("--interval", type=float, default=None)
    run.add_argument("--max-cycles", type=int, default=None)
    run.add_argument("--baseline", action="store_true", help="Registra un punto de partida eliminado.")

    watch = sub.add_parser("watch", help="Vigila hifas continuamente.")
    execution(watch)
    watch.add_argument("--watch", action="store_true", help=argparse.SUPPRESS)
    watch.add_argument("--interval", type=float, default=None)
    watch.add_argument("--max-cycles", type=int, default=None)

    sub.add_parser("status", help="Muestra el estado sin revelar credenciales.")
    sub.add_parser("stop", help="Detiene el puente.")
    sub.add_parser("activate", help="Activa el puente local.")
    imp = sub.add_parser("import", help="Importa una configuración JSON sin credenciales.")
    imp.add_argument("file")

    tn = sub.add_parser("testnet", help="Activa o revisa el modo solo-testnet.")
    tn.add_argument("action", choices=("enable", "check"))
    tn.add_argument("--binance-futures", choices=("testnet", "demo"))
    tn.add_argument("--binance-spot", choices=("testnet", "demo"))
    tn.add_argument("--kraken-futures", choices=("demo", "validate"))
    tn.add_argument("--bybit", choices=("testnet", "demo"), help="Entorno de prueba para Bybit spot y futuros.")
    tn.add_argument("--execute", action="store_true", help="Permite colocar órdenes con fondos ficticios en los servidores de prueba.")
    tn.add_argument("--offline", action="store_true", help="No consulta los servidores.")
    ck = sub.add_parser("check-keys", help="Comprueba claves de Bybit, KuCoin y Coinbase en solo lectura (no opera).")
    ck.add_argument("--exchange", choices=("bybit", "kucoin", "coinbase", "all"), default="all")
    ck.add_argument("--prefix", default=None, help="Prefijo de credenciales de una subcuenta.")
    ck.add_argument("--json", action="store_true", help="Salida en JSON.")
    st = sub.add_parser("stats", help="Verifica un historial público de hifas (sin credenciales).")
    st.add_argument("log_id", help="Identificador plog_...")
    st.add_argument("--leader", default=None, help="Agente ag_... que debe ser el autor.")

    dv = sub.add_parser("device", help="Vincula este equipo a un seguimiento de hifas.")
    dv.add_argument("action", choices=("show", "link"))
    dv.add_argument("request_id", nargs="?", help="Identificador frq_... (para link).")
    dv.add_argument("--replace", action="store_true", help="Reemplaza el dispositivo vinculado antes.")
    dv.add_argument("--confirm", action="store_true", help="Obtiene también el token de confirmación.")
    dv.add_argument("--agent-key-file", help="Archivo privado con la clave del agente. Si falta, se pide sin mostrarla.")

    args = parser.parse_args(argv)
    if args.command is None:
        args.command = "ui"
        args.port = 8787
        args.no_browser = False
        args.watch = False
        args.ui_dry_run = False
    from bridge.bind import bind_host
    try:
        bind_host()
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    app = App(args.home)
    try:
        if args.command == "ui":
            from bridge.bind import bind_host
            from bridge.web import LocalServer
            if not 0 <= args.port <= 65535:
                parser.error("Puerto no válido.")
            if args.ui_dry_run and not args.watch:
                parser.error("--dry-run solo se usa con --watch.")
            host = bind_host()
            try:
                server = LocalServer(app, args.port, host)
            except OSError:
                print(f"No se pudo abrir {host}:{args.port}. Prueba otro puerto con --port.", file=sys.stderr)
                return 2
            url = f"http://127.0.0.1:{server.server_address[1]}/"
            print(f"ZAPI Bridge: {url}", flush=True)
            print("Ctrl+C para cerrar / Ctrl+C to close.", flush=True)

            def terminate(signum, frame):
                raise KeyboardInterrupt
            signal.signal(signal.SIGTERM, terminate)
            if not args.no_browser:
                t = threading.Timer(0.4, lambda: webbrowser.open(url)); t.daemon = True; t.start()
            if args.watch:
                try:
                    app.start_watch(live=not args.ui_dry_run)
                    log("Vigilancia iniciada / Watching started (" + ("dry-run" if args.ui_dry_run else "live") + ").")
                except Blocked as e:
                    log("Vigilancia no iniciada / Watching not started: " + app.redact(e.reason))
            try:
                server.serve_forever(poll_interval=0.25)
            except KeyboardInterrupt:
                pass
            finally:
                app.close()
                server.server_close()
            return 0

        if args.command == "status":
            emit(app.status())
            return 0
        if args.command == "stop":
            app.pause()
            emit({"active": False})
            return 0
        if args.command == "activate":
            app.activate()
            emit({"active": True})
            return 0
        if args.command == "import":
            from bridge.app import parse_json
            app.save_config(parse_json(Path(args.file).read_text(encoding="utf-8-sig")))
            emit({"imported": True, "active": False})
            return 0

        if args.command == "testnet":
            from bridge import testnet
            if args.action == "enable":
                picks = {k: getattr(args, k) for k in ("binance_futures", "binance_spot", "kraken_futures") if getattr(args, k)}
                if args.bybit:
                    picks.update(bybit_spot=args.bybit, bybit_futures=args.bybit)
                emit(testnet.setup(app, picks, args.execute))
                return 0
            out = testnet.report(app, probe=not args.offline)
            emit(out)
            return 0 if out["ok"] else 2
        if args.command == "check-keys":
            from bridge import check_keys, testnet
            rows = check_keys.run(args.exchange, app.env_path, args.prefix, testnet=testnet.enabled(app.load_config()))
            if args.json:
                emit(app.redact(rows))
            else:
                print(app.redact(check_keys.render(rows)), flush=True)
            return check_keys.exit_code(rows)
        if args.command == "device":
            from bridge import device
            if args.action == "show":
                emit(device.show(app))
                return 0
            if not args.request_id:
                parser.error("Indica el identificador frq_...")
            if args.agent_key_file:
                from bridge.hifas import load_agent_key
                key = load_agent_key({"HIFAS_BRIDGE_AGENT_KEY_FILE": args.agent_key_file})
            else:
                import getpass
                key = getpass.getpass("Clave del agente de hifas (no se guarda): ")
            emit(app.redact(device.link(app, args.request_id, key, replace=args.replace, confirm=args.confirm)))
            return 0
        if args.command == "stats":
            out = app.verify_public_stats(args.log_id, args.leader)
            emit(out)
            return 0 if out.get("valid") else 2

        watching = args.command == "watch" or getattr(args, "watch", False)
        if getattr(args, "baseline", False):
            if watching:
                parser.error("--baseline no se puede combinar con vigilancia.")
            result = app.run_once(live=args.live, baseline=True)
        elif watching:
            interval = args.interval
            if interval is None:
                interval = app.load_config().get("watch_interval", 30)
            validate_interval(interval)
            cancel = threading.Event()

            def terminate(signum, frame):
                cancel.set()
            signal.signal(signal.SIGTERM, terminate)
            try:
                out = app.watch(live=args.live, interval=interval, max_cycles=args.max_cycles,
                                cancel=cancel, log=log)
            except KeyboardInterrupt:
                cancel.set()
                log("Vigilancia detenida.")
                return 0
            return 2 if out["cycles"] == 0 else 0
        else:
            result = app.run_once(live=args.live)
        emit(result)
        return 2 if any(str(e.get("decision", "")).startswith("blocked_") for e in result["results"]) else 0
    except Blocked as e:
        emit({"decision": e.decision, "reason": app.redact(e.reason)})
        return 2
    except OSError:
        emit({"decision": "blocked_local", "reason": "No se pudo acceder a un archivo local."})
        return 2

if __name__ == "__main__":
    sys.exit(main())
