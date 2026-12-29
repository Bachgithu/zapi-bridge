"""Testnet lock: with "testnet" set in the configuration no exchange order can reach real money.

  "testnet": true
  "testnet": {"binance_futures": "demo", "binance_spot": "testnet", "kraken_futures": "validate"}

Binance and Bybit services are pinned to a test host. Kraken Spot, KuCoin and Coinbase have no usable
testnet and must stay in validate
mode (test_mode=true). A production URL left in .env is refused instead of being overridden, so
real API keys are never sent to a test host by accident.
"""
from urllib.parse import urlsplit

from .security import Blocked, deny

ENV = {"binance_futures": "BINANCE_FUTURES_BASE_URL", "binance_spot": "BINANCE_BASE_URL",
       "kraken_futures": "KRAKEN_FUTURES_BASE_URL", "kraken_spot": "KRAKEN_BASE_URL"}
PROFILES = {
    "binance_futures": {"testnet": "https://testnet.binancefuture.com", "demo": "https://demo-fapi.binance.com"},
    "binance_spot": {"testnet": "https://testnet.binance.vision", "demo": "https://demo-api.binance.com"},
    "kraken_futures": {"demo": "https://demo-futures.kraken.com", "validate": "https://futures.kraken.com"},
    "kraken_spot": {"validate": "https://api.kraken.com"},
}
DEFAULTS = {"binance_futures": "testnet", "binance_spot": "testnet", "kraken_futures": "demo", "kraken_spot": "validate"}
EXTRA = {"binance_spot": ("https://api1.testnet.binance.vision",)}
PROBE = {"binance_futures": "/fapi/v1/ping", "binance_spot": "/api/v3/ping",
         "kraken_futures": "/derivatives/api/v3/tickers", "kraken_spot": "/0/public/Time"}
KEYS = {"binance_futures": ("BINANCE_FUTURES_API_KEY", "BINANCE_API_KEY"), "binance_spot": ("BINANCE_API_KEY",),
        "kraken_futures": ("KRAKEN_FUTURES_API_KEY",), "kraken_spot": ("KRAKEN_API_KEY",)}
RETIRED = "https://demo-futures.kraken.com"
for _k in ("bybit_spot", "bybit_futures"):
    ENV[_k], DEFAULTS[_k], PROBE[_k], KEYS[_k] = "BYBIT_BASE_URL", "testnet", "/v5/market/time", ("BYBIT_API_KEY",)
    PROFILES[_k] = {"testnet": "https://api-testnet.bybit.com", "demo": "https://api-demo.bybit.com"}
for _k, _e, _u, _p, _keys in (
        ("kucoin_spot", "KUCOIN_BASE_URL", "https://api.kucoin.com", "/api/v1/timestamp", ("KUCOIN_API_KEY",)),
        ("kucoin_futures", "KUCOIN_FUTURES_BASE_URL", "https://api-futures.kucoin.com", "/api/v1/timestamp",
         ("KUCOIN_FUTURES_API_KEY", "KUCOIN_API_KEY")),
        ("coinbase_spot", "COINBASE_BASE_URL", "https://api.coinbase.com", "/api/v3/brokerage/time", ("COINBASE_API_KEY",))):
    ENV[_k], DEFAULTS[_k], PROBE[_k], KEYS[_k], PROFILES[_k] = _e, "validate", _p, _keys, {"validate": _u}


def enabled(cfg):
    v = cfg.get("testnet") if isinstance(cfg, dict) else None
    return v is True or isinstance(v, dict)


def profile(cfg, kind):
    v = cfg.get("testnet")
    return (v.get(kind) if isinstance(v, dict) else None) or DEFAULTS[kind]


def _services(cfg):
    ad = cfg.get("service_adapters") or {}
    return [(s, ad[s]) for s in cfg.get("services") or [] if isinstance(ad, dict) and isinstance(ad.get(s), dict)
            and ad[s].get("adapter") in PROFILES]


def validate_testnet(cfg):
    v = cfg.get("testnet")
    if v is None or v is False:
        return cfg
    if v is not True and not isinstance(v, dict):
        deny("blocked_allowlist", "testnet debe ser true, false o un objeto por exchange.")
    for kind, p in (v.items() if isinstance(v, dict) else ()):
        if kind not in PROFILES or not isinstance(p, str) or p not in PROFILES[kind]:
            opts = ", ".join(PROFILES.get(kind, ())) or ", ".join(PROFILES)
            deny("blocked_allowlist", f"testnet.{str(kind)[:30]} no válido; usa {opts}.")
    for s, c in _services(cfg):
        if profile(cfg, c["adapter"]) == "validate" and c.get("test_mode", True) is not True:
            deny("blocked_risk", f"{s}: con testnet activo este exchange solo admite validación (test_mode=true).")
    return cfg


def resolve(cfg, kind, current=None):
    current = (current or "").rstrip("/")
    chosen = PROFILES[kind][profile(cfg, kind)]
    explicit = isinstance(cfg.get("testnet"), dict) and kind in cfg["testnet"]
    if not current or current == chosen:
        return chosen
    if profile(cfg, kind) != "validate":
        allowed = {u for p, u in PROFILES[kind].items() if p != "validate"} | set(EXTRA.get(kind, ()))
        if current in allowed:
            return chosen if explicit else current
    deny("blocked_testnet", f"testnet activo: {ENV[kind]} apunta a {urlsplit(current).hostname or 'otro servidor'}. "
         f"Usa una carpeta aparte con claves de prueba y {chosen}.")


def guard_env(adapter, env):
    """Called on every read of the exchange settings by an adapter or venue."""
    cfg = getattr(adapter, "cfg", None)
    if not enabled(cfg):
        return env
    kind = cfg["service_adapters"][adapter.service]["adapter"]
    if profile(cfg, kind) == "validate" and cfg["service_adapters"][adapter.service].get("test_mode", True) is not True:
        deny("blocked_testnet", "testnet activo: este exchange solo admite validación.")
    return {**env, ENV[kind]: resolve(cfg, kind, env.get(ENV[kind]))}


def setup(app, choices=None, execute=False):
    """Turn the lock on for this folder. execute=True lets test-host services place (fake-money) orders."""
    if not app.config_path.exists():
        deny("blocked_allowlist", "Primero importa o guarda una configuración en esta carpeta.")
    with app.mutex:
        cfg = app.load_config()
        cfg["testnet"] = dict(choices) if choices else True
        for _, c in _services(cfg):
            kind = c["adapter"]
            if profile(cfg, kind) == "validate":
                c["test_mode"] = True
            elif execute:
                c["test_mode"] = False
        validate_testnet(cfg)
        env = app.read_local_env()
        for kind in {c["adapter"] for _, c in _services(cfg)}:
            env[ENV[kind]] = resolve(cfg, kind, env.get(ENV[kind]))
        app.save_config(cfg)
        app.write_local_env(env)
    return report(app, probe=False)


def report(app, probe=True, http=None, connect=None):
    """Show where each exchange service points. Probes are public and send no credentials."""
    from .exchanges import USER_AGENT, http_request, proxy_map, read_env_file
    from .subaccounts import credential_prefix_for_service
    from .watch_feeds import WS_URLS
    from .ws_client import WebSocket
    http, connect = http or http_request, connect or WebSocket
    cfg = app.executable(app.load_config())
    env = read_env_file(app.env_path)
    rows, ok = [], enabled(cfg)
    for s, c in _services(cfg):
        kind = c["adapter"]
        prefix = credential_prefix_for_service(cfg, s)
        names = [f"{prefix}_{k}" if prefix else k for k in KEYS[kind]]
        row = {"service": s, "exchange": kind, "keys_present": any(env.get(k) for k in names),
               "orders": "validate_only" if c.get("test_mode", True) else "placed"}
        rows.append(row)
        if not enabled(cfg):
            row.update(ok=False, problem="testnet no está activo en la configuración.")
            continue
        try:
            validate_testnet(cfg)
            base = resolve(cfg, kind, env.get(ENV[kind]))
        except Blocked as e:
            row.update(ok=False, problem=e.reason)
            ok = False
            continue
        ws = WS_URLS.get((kind, urlsplit(base).hostname))
        row.update(profile=profile(cfg, kind), rest=base, websocket=ws, ok=row["keys_present"])
        if not row["keys_present"]:
            row["problem"] = f"Falta {names[0]} en .env."
        if probe:
            proxies = proxy_map(env)
            status, body, _ = http("GET", base + PROBE[kind], {"Accept": "application/json", "User-Agent": USER_AGENT},
                                   None, proxies)
            row["rest_ok"] = status == 200 and isinstance(body, dict)
            row["websocket_ok"] = False
            if ws and row["rest_ok"] and not kind.startswith("kucoin"):  # KuCoin streams need a token
                try:
                    connect(ws.format(key="probe"), proxy=env.get("BINANCE_PROXY_URL") if proxies else None).close()
                    row["websocket_ok"] = True
                except Exception:
                    pass
            if not row["rest_ok"]:
                row["ok"] = False
                row["problem"] = ("Kraken retiró demo-futures.kraken.com. Usa --kraken-futures validate."
                                  if base == RETIRED else f"{base} no responde (HTTP {status}).")
        ok = ok and row["ok"]
    return {"testnet": enabled(cfg), "ok": ok and bool(rows), "services": rows}
