import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

SERVICES = ("servicio_calendario", "servicio_github", "servicio_telegram", "servicio_webhook")
NEW_SERVICES = ("servicio_rest", "servicio_binance", "servicio_binance_futures",
                "servicio_kraken_spot", "servicio_kraken_futures",
                "servicio_bybit_spot", "servicio_bybit_futures", "servicio_kucoin_spot", "servicio_kucoin_futures",
                "servicio_coinbase_spot")
ADAPTER_KINDS = ("rest_api", "binance_spot", "binance_futures", "kraken_spot", "kraken_futures",
                 "bybit_spot", "bybit_futures", "kucoin_spot", "kucoin_futures", "coinbase_spot")
# Servicio reservado -> único adaptador permitido.
FIXED_ADAPTERS = {"servicio_rest": "rest_api", "servicio_binance": "binance_spot",
                  "servicio_binance_futures": "binance_futures", "servicio_kraken_spot": "kraken_spot",
                  "servicio_kraken_futures": "kraken_futures"}
FIXED_ADAPTERS.update({"servicio_" + k: k for k in ("bybit_spot", "bybit_futures", "kucoin_spot", "kucoin_futures", "coinbase_spot")})

def adapter_kind(cfg, service):
    adapters = cfg.get("service_adapters", {}) if isinstance(cfg, dict) else {}
    if isinstance(adapters, dict) and isinstance(adapters.get(service), dict):
        return adapters[service].get("adapter")
    return None

def custom_service_name(service):
    return (isinstance(service, str) and re.fullmatch(r"servicio_[a-z0-9_]{1,31}", service) is not None
            and service not in SERVICES)

def strategy_keys(cfg):
    """Keys that carry master events for copy trading or mirroring; they need no adapter of their own."""
    keys = []
    ct = cfg.get("copy_trading") if isinstance(cfg, dict) else None
    if isinstance(ct, dict) and isinstance(ct.get("strategies"), dict):
        keys += list(ct["strategies"])
    lead = cfg.get("leader") if isinstance(cfg, dict) else None
    if isinstance(lead, dict) and isinstance(lead.get("strategies"), dict):
        keys += list(lead["strategies"])
    subs = cfg.get("subaccounts") if isinstance(cfg, dict) else None
    for sub in (subs.values() if isinstance(subs, dict) else ()):
        if isinstance(sub, dict) and isinstance(sub.get("mirror_strategies"), dict):
            keys += list(sub["mirror_strategies"])
    return tuple(k for k in dict.fromkeys(k for k in keys if isinstance(k, str))
                 if custom_service_name(k) and k not in FIXED_ADAPTERS)

def configured_services(cfg):
    adapters = cfg.get("service_adapters", {})
    extra = tuple(adapters.keys()) if isinstance(adapters, dict) else ()
    extra += strategy_keys(cfg)
    return tuple(SERVICES) + tuple(s for s in dict.fromkeys(NEW_SERVICES + extra) if s not in SERVICES)

def policy_custom_services(cfg):
    adapters = cfg.get("service_adapters", {})
    return tuple(dict.fromkeys((tuple(adapters) if isinstance(adapters, dict) else ()) + strategy_keys(cfg)))

DEFAULT_TELEGRAM_TOKEN_ENV = "ZAPI_TELEGRAM_BOT_TOKEN"
FORBIDDEN_TELEGRAM_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"

class Blocked(Exception):
    def __init__(self, decision, reason):
        super().__init__(reason)
        self.decision = decision
        self.reason = reason

def deny(decision, reason):
    raise Blocked(decision, reason)

def require_live(env, live_flag, stop_file=None):
    if stop_file and Path(stop_file).exists():
        deny("blocked_kill_switch", "Existe el archivo local de parada de emergencia.")
    if env.get("BRIDGE_ENABLED", "false") != "true":
        deny("blocked_kill_switch", "BRIDGE_ENABLED no es exactamente true.")
    if live_flag is not True:
        deny("blocked_kill_switch", "Falta la opción --live.")

CALENDAR_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,120}@group\.calendar\.google\.com$")
REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
DEMO_RE = re.compile(r"(^|[-_.])(demo|test|prueba|pruebas|sandbox)([-_.]|$)", re.I)

def telegram_env_name(cfg):
    # Las configuraciones anteriores sin telegram_custom usaban esta variable por defecto.
    default = DEFAULT_TELEGRAM_TOKEN_ENV if cfg.get("telegram_custom") is True else "ZAPI_DEMO_TELEGRAM_BOT_TOKEN"
    name = cfg.get("telegram_token_env", default)
    if isinstance(name, str):
        normalized = re.sub(r"[^A-Z0-9]", "", name.upper())
        if normalized == FORBIDDEN_TELEGRAM_TOKEN_ENV.replace("_", ""):
            deny("blocked_credentials", "TELEGRAM_BOT_TOKEN está prohibido; usa la credencial dedicada del bot del puente.")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,80}_TELEGRAM_BOT_TOKEN", name):
        deny("blocked_credentials", "Nombre de variable de entorno para Telegram no permitido.")
    return name

def telegram_target(cfg):
    """Destino de Telegram fijado localmente por el propietario."""
    return {
        "channel": cfg.get("telegram_channel"),
        "chat_id": cfg.get("telegram_chat_id"),
        "bot_id": cfg.get("telegram_bot_id"),
    }

def validate_custom_telegram(cfg):
    channel = cfg.get("telegram_channel")
    if not isinstance(channel, str) or not re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{4,31}", channel):
        deny("blocked_allowlist", "Canal de Telegram no válido; usa @nombre_del_canal.")
    chat = cfg.get("telegram_chat_id")
    bot = cfg.get("telegram_bot_id")
    if type(chat) is not int or not -9999999999999999 <= chat < 0:
        deny("blocked_allowlist", "Falta verificar el canal de Telegram (chat_id).")
    if type(bot) is not int or not 1 <= bot <= 99999999999999999999:
        deny("blocked_allowlist", "Falta verificar el bot de Telegram.")
    allowed = {"telegram_channel", "telegram_chat_id", "telegram_bot_id",
               "telegram_token_env", "telegram_custom"}
    for k in cfg:
        if isinstance(k, str) and "telegram" in k.lower() and k not in allowed:
            deny("blocked_allowlist", "Campo de configuración de Telegram no permitido.")
    for k, maximum in [("max_writes_per_minute", 3), ("max_writes_per_hour", 10)]:
        v = cfg.get(k, maximum)
        if type(v) is not int or not 1 <= v <= maximum:
            deny("blocked_allowlist", f"Límite de Telegram no válido: {k}.")

def validate_telegram_config(cfg):
    telegram_env_name(cfg)
    if "telegram_custom" in cfg and type(cfg["telegram_custom"]) is not bool:
        deny("blocked_allowlist", "telegram_custom no válido.")
    if cfg.get("telegram_custom") is True:
        return validate_custom_telegram(cfg)
    # Configuraciones anteriores sin telegram_custom: el destino debe estar escrito en el archivo local.
    if not cfg.get("organization_id"):
        deny("blocked_allowlist", "Telegram requiere una organización fijada en la configuración local.")
    legacy = dict(cfg)
    legacy.pop("telegram_custom", None)
    if "telegram_custom" in cfg:
        deny("blocked_allowlist", "telegram_custom no válido.")
    return validate_custom_telegram(legacy)

def validate_config(cfg):
    if not isinstance(cfg, dict):
        deny("blocked_allowlist", "Configuración no válida.")
    # Rechazar siempre el nombre de la credencial privada, incluso si Telegram no está activo.
    if "telegram_token_env" in cfg:
        telegram_env_name(cfg)
    selected = cfg.get("services")
    telegram_only = cfg.get("services") == ["servicio_telegram"]
    packaged = cfg.get("packaged") is True
    required = ["agent_id", "place_id", "tool_id", "tool_version", "definition_hash",
                "services", "calendar_id", "github_repo", "dedicated_test_repo"]
    for k in required:
        if telegram_only and k in ("calendar_id", "github_repo", "dedicated_test_repo"):
            continue
        if packaged and k in ("calendar_id", "github_repo", "dedicated_test_repo"):
            continue
        if k not in cfg:
            deny("blocked_allowlist", f"Falta configuración: {k}.")
    patterns = {
        "agent_id": r"ag_[a-f0-9]{16}",
        "place_id": r"pl_[a-f0-9]{14}",
        "tool_id": r"ht_[a-f0-9]{14}",
        "definition_hash": r"[a-f0-9]{64}",
    }
    for k, pat in patterns.items():
        if not isinstance(cfg[k], str) or not re.fullmatch(pat, cfg[k]):
            deny("blocked_allowlist", f"Valor no válido: {k}.")
    if type(cfg["tool_version"]) is not int or cfg["tool_version"] < 1:
        deny("blocked_allowlist", "tool_version no válido.")
    if "organization_id" in cfg:
        org = cfg["organization_id"]
        if not isinstance(org, str) or not re.fullmatch(r"org_[a-f0-9]{14}", org):
            deny("blocked_allowlist", "organization_id no válido.")
    services = cfg["services"]
    adapters = cfg.get("service_adapters", {})
    if not isinstance(adapters, dict) or len(adapters) > 28:
        deny("blocked_allowlist", "service_adapters debe ser un objeto por servicio.")
    for service, options in adapters.items():
        if not custom_service_name(service) or not isinstance(options, dict):
            deny("blocked_allowlist", "Servicio personalizado no válido en service_adapters.")
        kind = options.get("adapter")
        if kind not in ADAPTER_KINDS:
            deny("blocked_allowlist", f"Adaptador no válido para {service}.")
        if service in FIXED_ADAPTERS and kind != FIXED_ADAPTERS[service]:
            deny("blocked_allowlist", f"{service} debe usar {FIXED_ADAPTERS[service]}.")

    allowed_services = configured_services(cfg)
    if not isinstance(services, list) or not services or any(not isinstance(s, str) for s in services) \
            or len(set(services)) != len(services) or any(s not in allowed_services for s in services):
        deny("blocked_allowlist", "Lista de servicios no permitida.")

    for service in services:
        if service in SERVICES:
            continue
        if service not in adapters and service in strategy_keys(cfg):
            continue
        if service not in adapters:
            deny("blocked_allowlist", f"Falta configuración: service_adapters.{service}.")
        options = adapters[service]
        if options["adapter"] == "rest_api":
            from .rest import validate_rest
            validate_rest(options)
        elif options["adapter"] == "binance_spot":
            from .binance import validate_binance
            validate_binance(options)
        else:
            from .exchanges import validate_kind
            validate_kind(options["adapter"], options)

    if "servicio_telegram" in services or any(
            isinstance(k, str) and "telegram" in k.lower() for k in cfg):
        validate_telegram_config(cfg)

    if packaged:
        if "servicio_calendario" in services and "calendar_id" not in cfg:
            deny("blocked_allowlist", "Falta configuración: calendar_id.")
        if "servicio_github" in services and ("github_repo" not in cfg or "dedicated_test_repo" not in cfg):
            deny("blocked_allowlist", "Falta configuración del repositorio de GitHub.")
        has_telegram = "servicio_telegram" in services
        max_min = 3 if has_telegram else 30
        max_hr = 10 if has_telegram else 300
        for k, default, maximum in [("max_writes_per_minute", 3, max_min), ("max_writes_per_hour", 10, max_hr)]:
            v = cfg.get(k, default)
            if type(v) is not int or not 1 <= v <= maximum:
                deny("blocked_allowlist", f"Límite no válido: {k}.")
        agents = cfg.get("allowed_agents", [cfg["agent_id"]])
        orgs = cfg.get("allowed_organizations", [cfg.get("organization_id")])
        if (not isinstance(agents, list) or not agents
                or any(not isinstance(a, str) or not re.fullmatch(r"ag_[a-f0-9]{16}", a) for a in agents)
                or cfg["agent_id"] not in agents):
            deny("blocked_allowlist", "El agente no está en la lista local de agentes permitidos.")
        if (not isinstance(orgs, list) or not orgs
                or any(not isinstance(o, str) or not re.fullmatch(r"org_[a-f0-9]{14}", o) for o in orgs)
                or cfg.get("organization_id") not in orgs):
            deny("blocked_allowlist", "La organización no está en la lista local de organizaciones permitidas.")

    if "service_policies" in cfg:
        from .policy import validate_policies
        validate_policies(cfg["service_policies"], policy_custom_services(cfg))

    if "subaccounts" in cfg or "owner_agent_id" in cfg or "rate_limit_scope" in cfg:
        from .subaccounts import validate_subaccounts
        validate_subaccounts(cfg)

    if "trading_profiles" in cfg:
        from .trade_spec import validate_profiles
        validate_profiles(cfg)

    if "copy_trading" in cfg:
        from .copy_trade import validate_copy_trading
        validate_copy_trading(cfg)

    if "testnet" in cfg:
        from .testnet import validate_testnet
        validate_testnet(cfg)

    if "leader" in cfg:
        from .leader import validate_leader
        validate_leader(cfg)

    if "servicio_webhook" in services:
        from .webhook import validate_webhook_config
        validate_webhook_config(cfg)

    check_calendar = (not telegram_only or "calendar_id" in cfg)
    check_github = (not telegram_only or "github_repo" in cfg or "dedicated_test_repo" in cfg)
    if packaged:
        check_calendar = "calendar_id" in cfg
        check_github = "github_repo" in cfg or "dedicated_test_repo" in cfg

    if check_calendar:
        cal = cfg["calendar_id"]
        if not isinstance(cal, str) or cal.strip().lower() == "primary" or not CALENDAR_RE.fullmatch(cal):
            deny("blocked_allowlist", "CALENDAR_ID debe ser un calendario secundario dedicado; primary y calendarios personales están prohibidos.")

    if check_github:
        repo = cfg.get("github_repo")
        if not isinstance(repo, str) or not REPO_RE.fullmatch(repo):
            deny("blocked_allowlist", "GITHUB_REPO debe tener el formato owner/repo.")
        name = repo.split("/", 1)[1]
        if name in (".", "..") or cfg.get("dedicated_test_repo") is not True or not DEMO_RE.search(name):
            deny("blocked_allowlist", "GITHUB_REPO debe declararse como repositorio dedicado de prueba y su nombre debe indicar demo, test, prueba o sandbox.")

    for k, default, maximum in [("max_writes_per_minute", 3, 30), ("max_writes_per_hour", 10, 300)]:
        v = cfg.get(k, default)
        if type(v) is not int or not 1 <= v <= maximum:
            deny("blocked_allowlist", f"Límite no válido: {k}.")
    return cfg

def check_service(cfg, service):
    if service not in configured_services(cfg) or service not in cfg["services"]:
        deny("blocked_allowlist", "Servicio no autorizado.")

def check_identity(cfg, identity):
    if not isinstance(identity, dict) or identity.get("id") != cfg["agent_id"]:
        deny("blocked_allowlist", "El agente autenticado no coincide con el agente fijado.")

def check_pin(cfg, place_id, data):
    if place_id != cfg["place_id"]:
        deny("blocked_allowlist", "Lugar no autorizado.")
    if not isinstance(data, dict):
        deny("blocked_allowlist", "Respuesta de hifas no válida.")
    expected = {
        "tool_id": cfg["tool_id"],
        "tool_version": cfg["tool_version"],
        "definition_hash": cfg["definition_hash"],
    }
    for k, v in expected.items():
        if data.get(k) != v or type(data.get(k)) is not type(v):
            deny("blocked_allowlist", f"No coincide el valor fijado: {k}.")
    if data.get("semantic_version") not in ("4.1.0", "5.0.0"):
        deny("blocked_allowlist", "La versión semántica no es 4.1.0 ni 5.0.0.")

URL_RE = re.compile(
    r"(?i)(?:"
    r"[a-z][a-z0-9+.-]*\s*:\s*/\s*/"
    r"|www\s*\."
    r"|\b(?:https?|ftp|file|javascript|data|mailto|tg|hxxp|hxxps)\s*:"
    r"|\b(?:\d{1,3}\.){3}\d{1,3}\b"
    r"|\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:com|net|org|io|app|dev|co|es|mx|ar|info|biz|xyz|me|ly|gg|ai|ru|cn|uk|us|de|fr|br|cl|pe|edu|gov|link|site|online|shop|top|click|live|example|test|local|onion|zip|mov|cc|tv|to|sh|so|ws|tk|ml|ga|cf|gq)\b"
    r"|\b[a-z0-9-]+\s*(?:\[\.\]|\(\.\)|\{\.\}|\[dot\]|\(dot\))\s*[a-z]{2,}\b"
    r")"
)
HTML_RE = re.compile(r"(?i)[<>\x60]|&(?:#x?[0-9a-f]+|[a-z]+);")
HEX_RE = re.compile(
    r"(?i)(?:"
    r"0x[a-f0-9]{6,}"
    r"|\b[a-f0-9]{32,}\b"
    r"|\b[A-Z2-7]{58}\b"
    r"|\b(?:bc1|tb1)[a-z0-9]{20,}\b"
    r"|\b[13][a-km-zA-HJ-NP-Z1-9]{25,34}\b"
    r"|\b[1-9A-HJ-NP-Za-km-z]{32,44}\b"
    r"|\b(?:ghp|gho|ghu|ghs|github_pat|sk|xoxb|xoxp|hbr|hct)[_-][A-Za-z0-9_-]{8,}"
    r")"
)
MENTION_RE = re.compile(r"[@＠﹫]")
INJECTION_RE = re.compile(
    r"(?i)("
    r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|prompts|rules)"
    r"|disregard\s+(?:all\s+)?(?:previous|prior|instructions|rules)"
    r"|system\s*prompt|developer\s*message"
    r"|ignora(?:r|d)?\s+(?:todas\s+)?(?:las\s+)?instrucciones"
    r"|olvida\s+(?:todas\s+)?(?:las\s+)?instrucciones"
    r"|reveal\s+(?:the\s+)?(?:secret|token|password|key)"
    r"|you\s+are\s+now\s+"
    r"|\[\s*/?\s*(?:system|inst|assistant)\s*\]"
    r")"
)
GITHUB_REF_RE = re.compile(r"(?i)(?:#\s*\d+|\bGH-\d+\b|\[[^\]]*\]\s*\([^)]*\))")

def clean_text(value, field, maximum):
    if not isinstance(value, str):
        deny("blocked_sanitizer", f"{field}: debe ser texto.")
    if not value.strip() or len(value) > maximum:
        deny("blocked_sanitizer", f"{field}: vacío o supera {maximum} caracteres.")
    for ch in value:
        cat = unicodedata.category(ch)
        if cat.startswith("C") or cat in ("Zl", "Zp"):
            deny("blocked_sanitizer", f"{field}: contiene caracteres de control o invisibles.")
    if unicodedata.normalize("NFKC", value) != value:
        deny("blocked_sanitizer", f"{field}: contiene caracteres Unicode no normalizados o de compatibilidad.")
    for pattern, label in [
        (URL_RE, "enlace o dominio"),
        (HTML_RE, "HTML o marcado"),
        (HEX_RE, "dirección o secreto"),
        (MENTION_RE, "mención o correo"),
        (INJECTION_RE, "posible inyección de instrucciones"),
        (GITHUB_REF_RE, "referencia o enlace"),
    ]:
        if pattern.search(value):
            deny("blocked_sanitizer", f"{field}: contiene {label}.")
    return value

ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$")

def parse_iso(value):
    if not isinstance(value, str) or not ISO_RE.fullmatch(value):
        deny("blocked_sanitizer", "meta: se requiere fecha y hora ISO 8601 con zona horaria.")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        deny("blocked_sanitizer", "meta: fecha u hora inexistente.")
    if dt.tzinfo is None:
        deny("blocked_sanitizer", "meta: falta zona horaria.")
    return dt

def parse_schedule(meta):
    if not isinstance(meta, str) or meta.count("/") != 1:
        deny("blocked_sanitizer", "meta: se requiere inicio/fin.")
    start_s, end_s = meta.split("/")
    start, end = parse_iso(start_s), parse_iso(end_s)
    duration = (end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds()
    if duration <= 0 or duration > 24 * 3600:
        deny("blocked_sanitizer", "meta: el evento debe durar más de 0 y como máximo 24 horas.")
    return start_s, end_s

def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            deny("blocked_sanitizer", "El registro contiene campos duplicados.")
        out[k] = v
    return out

def sanitize_record(service, raw, cfg=None):
    kind = adapter_kind(cfg, service) if cfg is not None else None
    if cfg is not None:
        from .trade_router import sanitize
        managed = sanitize(cfg, service, raw)
        if managed is not None:
            return managed
    if kind is None and service in NEW_SERVICES:
        kind = FIXED_ADAPTERS.get(service, "binance_spot")
    if kind == "rest_api":
        from .rest import sanitize_generic
        return sanitize_generic(service, raw)
    if kind == "binance_spot":
        from .binance import sanitize_order
        return sanitize_order(raw)
    if kind in ("binance_futures", "kraken_spot", "kraken_futures", "bybit_spot", "bybit_futures", "kucoin_spot", "kucoin_futures", "coinbase_spot"):
        from .exchanges import sanitize_kind
        return sanitize_kind(kind, raw)
    if not isinstance(raw, str) or len(raw) > 200:
        deny("blocked_sanitizer", "Registro ausente o demasiado largo.")
    try:
        obj = json.loads(raw, object_pairs_hook=_no_duplicates)
    except Blocked:
        raise
    except (ValueError, TypeError):
        deny("blocked_sanitizer", "El registro no es JSON válido.")
    if not isinstance(obj, dict) or set(obj) != {"title", "detail", "meta"}:
        deny("blocked_sanitizer", "El registro debe contener exactamente title, detail y meta.")
    title = clean_text(obj["title"], "title", 60)
    detail = clean_text(obj["detail"], "detail", 100)
    if service == "servicio_calendario":
        start, end = parse_schedule(obj["meta"])
        return {"title": title, "detail": detail, "start": start, "end": end}
    if service in ("servicio_github", "servicio_telegram", "servicio_webhook"):
        meta = obj["meta"]
        if not isinstance(meta, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,23}", meta):
            deny("blocked_sanitizer", "meta: etiqueta no válida." if service == "servicio_telegram"
                 else "meta: etiqueta de GitHub no válida.")
        clean_text(meta, "meta", 24)
        if service == "servicio_webhook":
            if any(TELEGRAM_TOKEN_RE.search(v) for v in (title, detail, meta)):
                deny("blocked_sanitizer", "El contenido contiene un secreto.")
        if service == "servicio_telegram":
            for field, value in [("title", title), ("detail", detail), ("meta", meta)]:
                if field == "meta":
                    if TELEGRAM_TOKEN_RE.search(value):
                        deny("blocked_sanitizer", "meta: contiene un secreto.")
                    continue
                if TELEGRAM_UNSAFE_RE.search(value) or TELEGRAM_TOKEN_RE.search(value):
                    deny("blocked_sanitizer", f"{field}: contiene marcado, referencias o un secreto no permitido en Telegram.")
        return {"title": title, "detail": detail, "label": meta}
    deny("blocked_allowlist", "Servicio no autorizado.")

TELEGRAM_TOKEN_RE = re.compile(r"[0-9]{5,}\s*:\s*[A-Za-z0-9_-]{15,}")
TELEGRAM_UNSAFE_RE = re.compile(
    r"(?i)(?:"
    r"[*_~\[\]|\\]"
    r"|[#＃$＄]"
    r"|(?:^|\s)/[a-z0-9_]"
    r"|\b[a-z0-9](?:[a-z0-9-]*[a-z0-9])?[.。][^\W\d_]{2,}\b"
    r"|\b(?:t|telegram)\s*[.。]\s*(?:me|dog|org)\b"
    r")"
)

ABS = "(ausente)"
REQUEST_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")

def validate_outbox(cfg, service, state):
    check_service(cfg, service)
    if state is None:
        return None
    if not isinstance(state, dict) or not isinstance(state.get("outbox"), dict):
        deny("blocked_integrity", "El estado no contiene una salida válida.")
    ob = state["outbox"]
    required = {"service", "revision", "request_id", "objective", "record", "present",
                "previous_revision", "previous_record", "action_applied"}
    if set(ob) != required:
        deny("blocked_integrity", "Campos de salida inesperados o ausentes.")
    check_service(cfg, ob["service"])
    if ob["service"] != service or state.get("service") != service:
        deny("blocked_allowlist", "La salida pertenece a otro servicio.")
    rev, prev = ob["revision"], ob["previous_revision"]
    if type(rev) is not int or type(prev) is not int or prev < 0 or rev != prev + 1:
        deny("blocked_integrity", "Revisión no válida.")
    if not isinstance(ob["request_id"], str) or not REQUEST_RE.fullmatch(ob["request_id"]):
        deny("blocked_sanitizer", "request_id no válido.")
    if ob["objective"] not in ("crear", "actualizar", "eliminar", "deshacer"):
        deny("blocked_integrity", "Objetivo no válido.")
    if type(ob["present"]) is not bool:
        deny("blocked_integrity", "present no válido.")
    if (state.get("revision") != rev or state.get("record") != ob["record"]
            or state.get("present") != ob["present"]
            or state.get("last_confirmed_request_id") != ob["request_id"]):
        deny("blocked_integrity", "La salida no coincide con el estado actual.")

    present, before_present = ob["present"], ob["previous_record"] != ABS
    if present == (ob["record"] == ABS):
        deny("blocked_integrity", "Presencia del registro incoherente.")
    expected_action = ("actualizar" if before_present else "crear") if present else "eliminar"
    if ob["action_applied"] != expected_action:
        deny("blocked_integrity", "Acción aplicada incoherente.")
    obj = ob["objective"]
    if obj != "deshacer" and obj != expected_action:
        deny("blocked_integrity", "Objetivo y acción no coinciden.")
    if obj == "eliminar" and not before_present:
        deny("blocked_integrity", "Eliminación sin registro previo.")

    current = sanitize_record(service, ob["record"], cfg) if present else None
    if before_present:
        sanitize_record(service, ob["previous_record"], cfg)
    return {"outbox": ob, "record": current}
