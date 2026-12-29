import copy
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path

from .adapters import DryRunAdapter, GitHubIssuesAdapter, GoogleCalendarAdapter
from .core import Bridge
from .hifas import CONFIRM_ENV, HifasSource, READER_ENV, load_agent_key
from .ledger import Ledger, append_startup_audit
from .security import (
    Blocked, SERVICES, deny, telegram_env_name, validate_config, _no_duplicates,
)
from .telegram import TelegramAdapter, TOKEN_RE
from .transport import HttpTransport, TransportError
from .webhook import WebhookAdapter, parse_webhook_url

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.5.0"
SECRETS = {
    "hifas": "HIFAS_BRIDGE_AGENT_KEY",
    "telegram": "ZAPI_TELEGRAM_BOT_TOKEN",
    "github": "HIFAS_BRIDGE_GITHUB_TOKEN",
    "calendar": "HIFAS_BRIDGE_GOOGLE_ACCESS_TOKEN",
    "webhook": "ZAPI_WEBHOOK_SECRET",
}
SERVICE_FIELDS = {
    "servicio_calendario": ("calendar_id",),
    "servicio_github": ("github_repo", "dedicated_test_repo"),
    "servicio_telegram": ("telegram_channel", "telegram_chat_id", "telegram_bot_id",
                          "telegram_token_env", "telegram_custom"),
    "servicio_webhook": ("webhook_url", "webhook_allowed_urls", "webhook_header",
                         "webhook_require_secret"),
}
CONFIG_KEYS = {
    "packaged", "agent_id", "organization_id", "place_id", "tool_id", "tool_version",
    "definition_hash", "allowed_agents", "allowed_organizations", "services",
    "max_writes_per_minute", "max_writes_per_hour", "watch_interval", "service_policies",
    "owner_agent_id", "subaccounts", "rate_limit_scope", "copy_trading", "trading_profiles", "leader", "testnet",
} | {f for fields in SERVICE_FIELDS.values() for f in fields} | {"service_adapters"}

SECRET_ENVS = set(SECRETS.values()) | {READER_ENV, CONFIRM_ENV}
BINANCE_ENVS = {"BINANCE_API_KEY", "BINANCE_API_SECRET", "BINANCE_BASE_URL", "BINANCE_PROXY_URL"}
EXCHANGE_ENVS = {
    "BINANCE_FUTURES_API_KEY", "BINANCE_FUTURES_API_SECRET", "BINANCE_FUTURES_BASE_URL",
    "KRAKEN_API_KEY", "KRAKEN_API_SECRET", "KRAKEN_BASE_URL",
    "KRAKEN_FUTURES_API_KEY", "KRAKEN_FUTURES_API_SECRET", "KRAKEN_FUTURES_BASE_URL",
}
# Credenciales editables desde el panel local (nombre -> variable .env).
EXCHANGE_SECRETS = {
    "binance_futures_key": "BINANCE_FUTURES_API_KEY",
    "binance_futures_secret": "BINANCE_FUTURES_API_SECRET",
    "kraken_key": "KRAKEN_API_KEY",
    "kraken_secret": "KRAKEN_API_SECRET",
    "kraken_futures_key": "KRAKEN_FUTURES_API_KEY",
    "kraken_futures_secret": "KRAKEN_FUTURES_API_SECRET",
}
EXCHANGE_URLS = {
    "binance_futures": "BINANCE_FUTURES_BASE_URL",
    "kraken_spot": "KRAKEN_BASE_URL",
    "kraken_futures": "KRAKEN_FUTURES_BASE_URL",
}
from . import xapi as _X
from .exchanges import MORE_ENVS as _MORE_ENVS, MORE_KINDS as _MORE_KINDS
EXCHANGE_ENVS = EXCHANGE_ENVS | _MORE_ENVS
EXCHANGE_SECRETS.update({f"{f.lower()}_{s.lower()}": f"{f}_API_{s}" for f in _X.FAMILIES for s in _X.fields(f)})
EXCHANGE_URLS.update(_X.URL_ENV)

def is_rest_env(name):
    from .rest import rest_env_name
    if not isinstance(name, str) or not re.search(r"_(SECRET|TOKEN|KEY|PASSWORD|CREDENTIALS)$", name):
        return False
    try:
        rest_env_name(name)
        return True
    except Blocked:
        return False

def secret_values(env):
    out = []
    for k, v in env.items():
        # Las URL de servidor de los exchanges no son secretas: si se ocultan, el panel
        # muestra "[oculto]" en lugar del servidor guardado.
        if v and k != "BRIDGE_ENABLED" and not k.endswith("_BASE_URL") and k not in _X.PUBLIC_ENVS:
            out.append(v)
            if k == CONFIRM_ENV:
                out.extend(x.strip() for x in v.split(",") if x.strip())
            if k.endswith("COINBASE_API_SECRET"):
                from .es256 import normalize_pem
                out.extend(x for x in normalize_pem(v).split() if len(x) > 16 and "PRIVATE" not in x)
            if k == "BINANCE_PROXY_URL":
                from urllib.parse import urlsplit, unquote
                try:
                    p = urlsplit(v)
                    if p.password:
                        out.extend([p.password, unquote(p.password)])
                except ValueError:
                    pass
    return out

SECRET_PATTERNS = re.compile(
    r"(?:[0-9]{5,}:[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|hbr_[A-Za-z0-9_-]{16,}|hct_[A-Za-z0-9_-]{16,}|ya29\.[A-Za-z0-9_-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")

def parse_json(raw):
    try:
        return json.loads(raw, object_pairs_hook=_no_duplicates)
    except Blocked:
        raise
    except (ValueError, TypeError, UnicodeError):
        deny("blocked_allowlist", "JSON no válido.")

def atomic_write(path, text):
    path = Path(path)
    if path.is_symlink():
        deny("blocked_allowlist", "No se permite escribir sobre enlaces simbólicos.")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".zapi-", dir=str(path.parent))
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            fd = None
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if fd is not None:
            os.close(fd)
        if os.path.exists(tmp):
            os.unlink(tmp)

def validate_interval(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        deny("blocked_allowlist", "El intervalo debe ser un número de segundos.")
    if not 10 <= value <= 86400:
        deny("blocked_allowlist", "El intervalo debe estar entre 10 y 86400 segundos.")
    return value

class DynamicEnv(Mapping):
    def __init__(self, app):
        self.app = app

    def _values(self):
        return self.app.environment()

    def __getitem__(self, key):
        return self._values()[key]

    def __iter__(self):
        return iter(self._values())

    def __len__(self):
        return len(self._values())

    def __repr__(self):
        return "<DynamicEnv>"


def sample_config():
    """Datos ficticios usados únicamente por la demostración sin conexión."""
    agent = "ag_" + "0" * 16
    org = "org_" + "0" * 14
    return {
        "packaged": True,
        "organization_id": org,
        "place_id": "pl_" + "0" * 14,
        "tool_id": "ht_" + "0" * 14,
        "tool_version": 1,
        "definition_hash": "0" * 64,
        "agent_id": agent,
        "allowed_agents": [agent],
        "allowed_organizations": [org],
        "services": list(SERVICES),
        "telegram_custom": True,
        "telegram_channel": "@tu_canal",
        "telegram_chat_id": -1000000000000,
        "telegram_bot_id": 1000000000,
        "telegram_token_env": "ZAPI_TELEGRAM_BOT_TOKEN",
        "github_repo": "owner/bridge-demo",
        "dedicated_test_repo": True,
        "calendar_id": "example-calendar@group.calendar.google.com",
        "webhook_url": "https://hooks.example.com/zapi",
        "webhook_allowed_urls": ["https://hooks.example.com/zapi"],
        "webhook_header": "X-ZAPI-Secret",
        "webhook_require_secret": False,
        "max_writes_per_minute": 3,
        "max_writes_per_hour": 10,
        "watch_interval": 30,
    }


class App:
    def __init__(self, root=ROOT, transport=None, webhook_transport=None, process_env=None):
        self.root = Path(root).resolve()
        self.runtime = self.root / "runtime"
        self.config_path = self.root / "config.local.json"
        self.env_path = self.root / ".env"
        self.stop_file = self.runtime / "STOP"
        self.transport = HttpTransport() if transport is None else transport
        if isinstance(self.transport, HttpTransport):
            self.transport.device_dir = self.runtime
        self.webhook_transport = webhook_transport
        self.process_env = os.environ if process_env is None else process_env
        self.mutex = threading.RLock()
        self.watch_thread = None
        self.watch_cancel = threading.Event()
        self.watch_mode = None
        self.last_result = None
        self.leader_rt = None

    # ---------- almacenamiento ----------
    def read_local_env(self):
        if not self.env_path.exists():
            return {}
        if self.env_path.is_symlink():
            deny("blocked_credentials", "El archivo .env no puede ser un enlace simbólico.")
        try:
            if os.name != "nt" and self.env_path.stat().st_mode & 0o077:
                os.chmod(self.env_path, 0o600)
            lines = self.env_path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            deny("blocked_credentials", "No se pudo leer el archivo local .env.")
        from .exchanges import join_pem_lines
        lines = join_pem_lines(lines)
        out = {}
        allowed = SECRET_ENVS | {"BRIDGE_ENABLED"}
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                deny("blocked_credentials", "El archivo local .env tiene una línea no válida.")
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if k not in allowed and k not in BINANCE_ENVS and k not in EXCHANGE_ENVS and not is_rest_env(k) \
                    and not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}_(?:KUCOIN|KUCOIN_FUTURES)_API_PASSPHRASE", k):
                deny("blocked_credentials", "El archivo local .env contiene una variable no permitida.")
            if k in out:
                deny("blocked_credentials", "El archivo local .env contiene variables duplicadas.")
            if v.startswith('"'):
                try:
                    v = json.loads(v)
                except ValueError:
                    deny("blocked_credentials", "El archivo local .env tiene un valor no válido.")
            elif len(v) >= 2 and v[0] == v[-1] == "'":
                v = v[1:-1]
            if not isinstance(v, str):
                deny("blocked_credentials", "El archivo local .env tiene un valor no válido.")
            out[k] = v
        return out

    def write_local_env(self, values):
        text = "".join(f"{k}={json.dumps(v, ensure_ascii=True)}\n" for k, v in sorted(values.items()))
        atomic_write(self.env_path, text)

    def environment(self):
        env = dict(self.read_local_env())
        if "BRIDGE_ENABLED" in self.process_env and self.process_env.get("BRIDGE_ENABLED") != "true":
            env["BRIDGE_ENABLED"] = "false"
        if self.stop_file.exists():
            env["BRIDGE_ENABLED"] = "false"
        return env

    def redact(self, value):
        try:
            env = self.read_local_env()
        except Blocked:
            env = {}
        secrets = secret_values(env)
        if isinstance(value, str):
            for secret in sorted(secrets, key=len, reverse=True):
                value = value.replace(secret, "[oculto]")
            return SECRET_PATTERNS.sub("[oculto]", value)
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        if isinstance(value, dict):
            return {k: self.redact(v) for k, v in value.items()}
        return value

    def example(self):
        return parse_json((ROOT / "config.example.json").read_text(encoding="utf-8"))

    def load_config(self):
        if self.config_path.exists():
            try:
                raw = self.config_path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                deny("blocked_allowlist", "No se pudo leer config.local.json.")
            return self.normalize(parse_json(raw))
        # Plantilla inicial sin destinos: el usuario debe completar sus propios datos.
        cfg = copy.deepcopy(self.example())
        for k in ("organization_id", "place_id", "tool_id", "definition_hash", "agent_id",
                  "telegram_channel", "github_repo", "calendar_id"):
            cfg[k] = ""
        for k in ("allowed_agents", "allowed_organizations"):
            cfg[k] = []
        cfg["telegram_chat_id"] = None
        cfg["telegram_bot_id"] = None
        cfg["services"] = []
        return cfg

    def normalize(self, data):
        if not isinstance(data, dict):
            deny("blocked_allowlist", "La configuración debe ser un objeto JSON.")
        cfg = copy.deepcopy(data)
        if "org_id" in cfg:
            if "organization_id" in cfg and cfg["organization_id"] != cfg["org_id"]:
                deny("blocked_allowlist", "La configuración contiene organizaciones diferentes.")
            cfg["organization_id"] = cfg.pop("org_id")

        known_secrets = []
        try:
            known_secrets = secret_values(self.read_local_env())
        except Blocked:
            pass

        def inspect(obj):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k == "secret_env_var":
                        from .rest import rest_env_name
                        rest_env_name(v)
                        if not is_rest_env(v):
                            deny("blocked_credentials", "secret_env_var debe terminar en _SECRET, _TOKEN, _KEY, _PASSWORD o _CREDENTIALS.")
                        continue
                    if k not in ("telegram_token_env", "webhook_require_secret", "credential_prefix") and re.search(
                            r"(?i)token|secret|password|passwd|credential|api[_-]?key|authorization|private", str(k)):
                        deny("blocked_credentials", "La configuración importada no debe contener credenciales. Guarda los tokens en la pestaña de servicios.")
                    inspect(v)
            elif isinstance(obj, list):
                for v in obj:
                    inspect(v)
            elif isinstance(obj, str):
                if SECRET_PATTERNS.search(obj) or any(s in obj for s in known_secrets):
                    deny("blocked_credentials", "La configuración contiene una posible credencial. Guarda los tokens por separado.")
        inspect(cfg)

        unknown = set(cfg) - CONFIG_KEYS
        if unknown:
            deny("blocked_allowlist", "Campos de configuración no permitidos: " +
                 ", ".join(sorted(str(k)[:60] for k in unknown)))
        if "telegram_token_env" in cfg:
            name = telegram_env_name(cfg)
            if name not in ("ZAPI_TELEGRAM_BOT_TOKEN", "ZAPI_DEMO_TELEGRAM_BOT_TOKEN"):
                deny("blocked_credentials", "Variable de Telegram no permitida en este paquete.")

        if "service_policies" in cfg:
            from .policy import normalize_policies
            from .security import policy_custom_services
            cfg["service_policies"] = normalize_policies(cfg["service_policies"], policy_custom_services(cfg))
        cfg["packaged"] = True
        cfg.setdefault("tool_version", 1)
        cfg.setdefault("services", [])
        cfg.setdefault("allowed_agents", [cfg.get("agent_id")])
        cfg.setdefault("allowed_organizations", [cfg.get("organization_id")])
        cfg.setdefault("max_writes_per_minute", 3)
        cfg.setdefault("max_writes_per_hour", 10)
        cfg.setdefault("watch_interval", 30)
        validate_interval(cfg["watch_interval"])

        patterns = {
            "agent_id": r"ag_[a-f0-9]{16}",
            "organization_id": r"org_[a-f0-9]{14}",
            "place_id": r"pl_[a-f0-9]{14}",
            "tool_id": r"ht_[a-f0-9]{14}",
            "definition_hash": r"[a-f0-9]{64}",
        }
        for k, pat in patterns.items():
            if not isinstance(cfg.get(k), str) or not re.fullmatch(pat, cfg[k]):
                deny("blocked_allowlist", f"Valor no válido: {k}.")
        if type(cfg["tool_version"]) is not int or cfg["tool_version"] < 1:
            deny("blocked_allowlist", "tool_version no válido.")
        services = cfg["services"]
        from .security import configured_services, strategy_keys
        if isinstance(services, list):
            adapters_now = cfg.get("service_adapters") if isinstance(cfg.get("service_adapters"), dict) else {}
            services = cfg["services"] = list(services)
            services += [k for k in strategy_keys(cfg) if k not in services and k not in adapters_now]
        if "trading_profiles" in cfg:
            from .trade_spec import validate_profiles
            validate_profiles(cfg)
        if (not isinstance(services, list) or any(not isinstance(s, str) or s not in configured_services(cfg) for s in services)
                or len(set(services)) != len(services)):
            deny("blocked_allowlist", "Lista de servicios no permitida.")
        if "service_adapters" in cfg:
            from .security import custom_service_name
            adapters = cfg["service_adapters"]
            if not isinstance(adapters, dict) or len(adapters) > 28:
                deny("blocked_allowlist", "service_adapters debe ser un objeto por servicio.")
            for service, options in adapters.items():
                if (not custom_service_name(service) or not isinstance(options, dict)
                        or options.get("adapter") not in ("rest_api", "binance_spot", "binance_futures",
                                                          "kraken_spot", "kraken_futures") + _MORE_KINDS):
                    deny("blocked_allowlist", "Servicio personalizado no válido en service_adapters.")
                from .rest import REST_KEYS
                from .binance import BINANCE_KEYS
                if options["adapter"] == "rest_api":
                    allowed_fields = REST_KEYS
                elif options["adapter"] == "binance_spot":
                    allowed_fields = BINANCE_KEYS
                else:
                    from .exchanges import kind_keys
                    allowed_fields = kind_keys(options["adapter"])
                if set(options) - allowed_fields:
                    deny("blocked_allowlist", f"Campos no permitidos en service_adapters.{service}.")
                from .security import FIXED_ADAPTERS
                if service in FIXED_ADAPTERS and options["adapter"] != FIXED_ADAPTERS[service]:
                    deny("blocked_allowlist", f"{service} debe usar {FIXED_ADAPTERS[service]}.")
        for k, pat in [("allowed_agents", r"ag_[a-f0-9]{16}"),
                       ("allowed_organizations", r"org_[a-f0-9]{14}")]:
            vals = cfg[k]
            if not isinstance(vals, list) or not vals or len(vals) > 50 or any(
                    not isinstance(v, str) or not re.fullmatch(pat, v) for v in vals):
                deny("blocked_allowlist", f"Lista no válida: {k}.")
        if cfg["agent_id"] not in cfg["allowed_agents"]:
            deny("blocked_allowlist", "El agente no está en la lista de agentes permitidos.")
        if cfg["organization_id"] not in cfg["allowed_organizations"]:
            deny("blocked_allowlist", "La organización no está en la lista de organizaciones permitidas.")
        has_tg = "servicio_telegram" in services
        for k, maximum in [("max_writes_per_minute", 3 if has_tg else 30),
                           ("max_writes_per_hour", 10 if has_tg else 300)]:
            if type(cfg[k]) is not int or not 1 <= cfg[k] <= maximum:
                deny("blocked_allowlist", f"Límite no válido: {k}.")

        for k in ("calendar_id", "github_repo", "telegram_channel", "webhook_url", "webhook_header"):
            if k in cfg and (not isinstance(cfg[k], str) or len(cfg[k]) > 2048):
                deny("blocked_allowlist", f"Valor no válido: {k}.")
        for k in ("telegram_chat_id", "telegram_bot_id"):
            if k in cfg and cfg[k] is not None and type(cfg[k]) is not int:
                deny("blocked_allowlist", f"Valor no válido: {k}.")
        for k in ("dedicated_test_repo", "telegram_custom", "webhook_require_secret"):
            if k in cfg and type(cfg[k]) is not bool:
                deny("blocked_allowlist", f"Valor no válido: {k}.")

        if "telegram_channel" in cfg or "servicio_telegram" in services:
            cfg["telegram_custom"] = True
            cfg["telegram_token_env"] = "ZAPI_TELEGRAM_BOT_TOKEN"
        if cfg.get("webhook_url"):
            parse_webhook_url(cfg["webhook_url"])
            if "webhook_allowed_urls" not in cfg:
                cfg["webhook_allowed_urls"] = [cfg["webhook_url"]]
        if "webhook_allowed_urls" in cfg:
            urls = cfg["webhook_allowed_urls"]
            if not isinstance(urls, list) or len(urls) > 10:
                deny("blocked_allowlist", "Lista de webhooks no válida.")
            for url in urls:
                parse_webhook_url(url)

        # Los servicios desactivados conservan sus campos para la interfaz,
        # pero no participan en la ejecución.
        executable = self.executable(cfg)
        if executable["services"]:
            # Telegram puede guardarse antes de detectar sus identificadores.
            pending_tg = ("servicio_telegram" in executable["services"] and
                          (executable.get("telegram_chat_id") is None or executable.get("telegram_bot_id") is None))
            if pending_tg:
                channel = executable.get("telegram_channel")
                if not isinstance(channel, str) or not re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{4,31}", channel):
                    deny("blocked_allowlist", "Canal de Telegram no válido; usa @nombre_del_canal.")
                executable["services"] = [s for s in executable["services"] if s != "servicio_telegram"]
                for f in SERVICE_FIELDS["servicio_telegram"]:
                    executable.pop(f, None)
            if executable["services"]:
                validate_config(executable)
        return cfg

    @staticmethod
    def executable(cfg):
        out = copy.deepcopy(cfg)
        out.pop("watch_interval", None)
        for service, fields in SERVICE_FIELDS.items():
            if service not in out.get("services", []):
                for f in fields:
                    out.pop(f, None)
            else:
                for f in fields:
                    if f in out and out[f] is None:
                        out.pop(f)
        return out

    def save_config(self, data):
        with self.mutex:
            cfg = self.normalize(data)
            with self.cycle_lock():
                # Todo cambio de configuración pausa el puente hasta que el propietario lo active.
                self._pause()
                atomic_write(self.config_path, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
            return cfg

    def secret_key(self, name, env_var=None):
        if not isinstance(name, str):
            deny("blocked_credentials", "Credencial desconocida.")
        if name in SECRETS and env_var is None:
            return SECRETS[name]
        fixed = {
            "binance_key": "BINANCE_API_KEY",
            "binance_secret": "BINANCE_API_SECRET",
            "binance_proxy": "BINANCE_PROXY_URL",
        }
        if name in fixed and env_var is None:
            return fixed[name]
        if name in EXCHANGE_SECRETS and env_var is None:
            return EXCHANGE_SECRETS[name]
        if isinstance(name, str) and name.startswith("subaccount:"):
            # subaccount:<PREFIX>:<KIND>:<key|secret>
            parts = name.split(":")
            if len(parts) != 4:
                deny("blocked_credentials", "Nombre de credencial de subcuenta no válido.")
            _, prefix, kind, field = parts
            kind_map = {
                "binance_spot": "BINANCE",
                "binance_futures": "BINANCE_FUTURES",
                "kraken_spot": "KRAKEN",
                "kraken_futures": "KRAKEN_FUTURES",
                **{k: v[1] for k, v in _X.KINDS.items()},
            }
            ok_fields = ("key", "secret", "passphrase") if kind.startswith("kucoin") else ("key", "secret")
            if (not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", prefix)
                    or kind not in kind_map or field not in ok_fields):
                deny("blocked_credentials", "Credencial de subcuenta no válida.")
            return f"{prefix}_{kind_map[kind]}_API_{field.upper()}"
        if name == "rest" or name.startswith("rest:"):
            service = "servicio_rest" if name == "rest" else name[5:]
            if env_var is not None:
                key = env_var
            else:
                cfg = self.load_config() if self.config_path.exists() else {}
                options = cfg.get("service_adapters", {}).get(service, {})
                key = options.get("secret_env_var", "REST_API_SECRET")
            if not is_rest_env(key):
                deny("blocked_credentials", "Nombre de variable de credencial REST no válido.")
            return key
        deny("blocked_credentials", "Credencial desconocida.")

    def set_binance_url(self, value):
        from .binance import base_url
        if not isinstance(value, str):
            deny("blocked_allowlist", "BINANCE_BASE_URL no válida.")
        value = value.strip()
        if value:
            value = base_url({"BINANCE_BASE_URL": value})
        with self.mutex:
            with self.cycle_lock():
                self._pause()
                env = self.read_local_env()
                if value:
                    env["BINANCE_BASE_URL"] = value
                else:
                    env.pop("BINANCE_BASE_URL", None)
                env["BRIDGE_ENABLED"] = "false"
                self.write_local_env(env)

    def set_exchange_url(self, adapter, value):
        if adapter not in EXCHANGE_URLS or not isinstance(value, str):
            deny("blocked_allowlist", "Servidor de exchange no válido.")
        value = value.strip()
        if value:
            if adapter in _MORE_KINDS:
                from .testnet import enabled as _tn
                base_url = lambda e: _X.base_url(adapter, e, _tn(self.load_config()))
            elif adapter == "binance_futures":
                from .binance_futures import base_url
            elif adapter == "kraken_spot":
                from .kraken_spot import base_url
            else:
                from .kraken_futures import base_url
            value = base_url({EXCHANGE_URLS[adapter]: value})
        with self.mutex:
            with self.cycle_lock():
                self._pause()
                env = self.read_local_env()
                if value:
                    env[EXCHANGE_URLS[adapter]] = value
                else:
                    env.pop(EXCHANGE_URLS[adapter], None)
                env["BRIDGE_ENABLED"] = "false"
                self.write_local_env(env)

    def save_subaccounts(self, payload):
        if not isinstance(payload, dict):
            deny("blocked_allowlist", "Datos de subcuentas no válidos.")
        with self.mutex:
            cfg = self.load_config() if self.config_path.exists() else {}
            next_cfg = copy.deepcopy(cfg)
            for k in ("owner_agent_id", "subaccounts", "rate_limit_scope",
                      "max_writes_per_minute", "max_writes_per_hour"):
                if k in payload:
                    if payload[k] is None:
                        next_cfg.pop(k, None)
                    else:
                        next_cfg[k] = payload[k]
            self._save_streams(cfg, next_cfg)

    def save_copy_trading(self, payload):
        if payload is not None and not isinstance(payload, dict):
            deny("blocked_allowlist", "Datos de copy trading no válidos.")
        with self.mutex:
            cfg = self.load_config() if self.config_path.exists() else {}
            next_cfg = copy.deepcopy(cfg)
            if payload is None:
                next_cfg.pop("copy_trading", None)
            else:
                next_cfg["copy_trading"] = payload
            self._save_streams(cfg, next_cfg)

    def _save_streams(self, old, new):
        from .security import strategy_keys
        gone = set(strategy_keys(old)) - set(strategy_keys(new)) - set(new.get("service_adapters") or {})
        new["services"] = [s for s in new.get("services", []) if s not in gone]
        if isinstance(new.get("service_policies"), dict):
            new["service_policies"] = {k: v for k, v in new["service_policies"].items() if k not in gone}
        self.save_config(new)

    def save_trading_profiles(self, payload):
        from .trade_spec import check_profile, validate_profiles
        if not isinstance(payload, dict):
            deny("blocked_allowlist", "Perfiles de trading no válidos.")
        validate_profiles({"trading_profiles": payload})
        with self.mutex:
            cfg = copy.deepcopy(self.load_config())
            profiles = {k: check_profile(v, k) for k, v in payload.items()}
            if profiles:
                cfg["trading_profiles"] = profiles
            else:
                cfg.pop("trading_profiles", None)
            return self.save_config(cfg)

    def compose_trade(self, payload):
        """Turn a form or JSON order into the compact record to publish on HEL. Places nothing."""
        from .trade_router import compose
        return compose(self.load_config(), payload)

    def trades(self):
        from .trade_engine import summary
        from .trade_venues import CAPS
        path = self.runtime / "ledger-live.sqlite3"
        rows = []
        if path.exists():
            try:
                db = sqlite3.connect(str(path), timeout=5)
                try:
                    rows = [summary(json.loads(r[0])) for r in
                            db.execute("SELECT data FROM trades ORDER BY rowid DESC LIMIT 30")]
                finally:
                    db.close()
            except sqlite3.Error:
                rows = []
        caps = {k: {a: list(b) if isinstance(b, tuple) else b for a, b in v.items()} for k, v in CAPS.items()}
        return self.redact({"trades": rows, "capabilities": caps})

    # ---------- control de copia y modo líder ----------
    def _exchange_adapters(self, cfg, ledger=None):
        from .binance import BinanceAdapter
        from .exchanges import adapter_class
        env, stop, out = DynamicEnv(self), str(self.stop_file), {}
        for service in cfg.get("services", []):
            kind = cfg.get("service_adapters", {}).get(service, {}).get("adapter")
            cls = BinanceAdapter if kind == "binance_spot" else \
                adapter_class(kind) if kind in ("binance_futures", "kraken_spot", "kraken_futures") + _MORE_KINDS else None
            from .exchanges import UnavailableAdapter, adapter_disabled
            if cls and adapter_disabled(kind):
                out[service] = UnavailableAdapter(kind, service)
            elif cls:
                out[service] = cls(cfg, service, env_path=self.env_path, env=env, live=True, stop_file=stop, ledger=ledger)
        return out

    def copy_overview(self):
        import time
        from . import copy_control as C
        from .leader import leader_strategies
        from .leader_runtime import open_hub
        from .signals import load_keys
        from .trade_router import copy_targets
        cfg = self.executable(self.load_config())
        targets, leads = copy_targets(cfg), leader_strategies(cfg)
        if not targets and not leads:
            return {"copies": [], "leader": {}, "leader_running": False}
        keys = load_keys(self.runtime)
        rt = self.leader_rt
        with open_hub(self.runtime, cfg, None) as hub:
            copies = [{"strategy": s, "account": a, "target": t, "stopped": C.stop_state(hub.store, s, a),
                       "halted": C.halt_state(hub.store, s, a, time.time()),
                       "open": len(hub.store.active(strategy=s, account=a))} for s, a, t in targets]
            leader = hub.status()
        for s, row in leader.items():
            row["transport"] = rt.transports.get(s) if rt else None
            row["keys_set"] = [ch for ch in row["signals"] if f"{ch}:{s}" in keys]
        return self.redact({"copies": copies, "leader": leader, "leader_running": bool(rt and rt.running())})

    def copy_control(self, data):
        from .trade_router import resume_copying, stop_copying
        if set(data) - {"strategy", "account", "action", "mode"} or not all(isinstance(v, str) for v in data.values()):
            deny("blocked_allowlist", "Solicitud de control de copia no válida.")
        cfg = self.executable(self.load_config())
        s, a, action, mode = data.get("strategy"), data.get("account", "follower_self"), data.get("action"), data.get("mode")
        ledger = Ledger(self.runtime, "live", cfg)
        try:
            if action == "resume":
                return {"ok": True, "results": resume_copying(cfg, ledger, s, a)}
            if action != "stop":
                deny("blocked_allowlist", "Acción no válida.")
            # The stop itself never waits for a running cycle.
            results = stop_copying(cfg, ledger, None, s, mode, account=a)
            if mode == "close_all" and not self.blocked_reason(True):
                from .trade_router import run_close_all
                import time
                try:
                    with self.cycle_lock(), ledger.lock():
                        results += run_close_all(cfg, ledger, self._exchange_adapters(cfg, ledger), s, a, time.time)
                except Blocked:
                    pass  # the next monitoring cycle carries it out
            return {"ok": True, "results": results}
        finally:
            ledger.close()

    def save_leader(self, payload):
        if payload is not None and not isinstance(payload, dict):
            deny("blocked_allowlist", "Datos de líder no válidos.")
        with self.mutex:
            cfg = self.load_config()
            new = copy.deepcopy(cfg)
            new.pop("leader", None)
            if payload is not None:
                new["leader"] = payload
            self._save_streams(cfg, new)

    def leader_control(self, data):
        from .leader import LOCK, keeps_stats, leader_strategies
        from .leader_runtime import open_hub
        from .signals import rotate_key
        from .stats import summarize
        cfg = self.executable(self.load_config())
        s, action = data.get("strategy"), data.get("action")
        c = leader_strategies(cfg).get(s) if isinstance(s, str) else None
        if c is None:
            deny("blocked_allowlist", "Estrategia de líder desconocida.")
        if action == "rotate_key":
            if data.get("channel") not in c.get("signals", []):
                deny("blocked_allowlist", "Ese canal de señales no está habilitado.")
            with self.mutex:
                return {"ok": True, "key": rotate_key(self.runtime, s, data["channel"])}
        with open_hub(self.runtime, cfg, None) as hub, LOCK:
            if action == "halt":
                hub.halt(s)
            elif action == "resume":
                hub.resume(s)
            elif action == "stats":
                if not keeps_stats(c):
                    deny("blocked_allowlist", "Configura public_stats o stats_key para llevar estadísticas.")
                from .public_stats import log_id_for
                b = hub.chain(s).bundle()
                return {"ok": True, "bundle": b, "stats": summarize(b["entries"]),
                        "public_log": log_id_for(hub.store, s, c)}
            else:
                deny("blocked_allowlist", "Acción no válida.")
        if self.leader_rt:
            self.leader_rt.wake.set()
        return {"ok": True}

    def verify_stats(self, data):
        import time
        from . import stats as S
        from .copy_trade import check_side_key
        from .trade_router import copy_strategies
        if "public_log" in data:
            return self.verify_public_stats(data["public_log"], data.get("leader"))
        cfg = self.executable(self.load_config())
        b, keys = data.get("bundle"), data.get("attest_keys") or []
        if not isinstance(b, dict) or not isinstance(keys, list) or len(keys) > 30:
            deny("blocked_allowlist", "Historial de estadísticas no válido.")
        s = b.get("strategy")
        c = copy_strategies(cfg).get(s) if isinstance(s, str) else None
        heads, att, seen = None, None, None
        if c:
            leader = cfg["copy_trading"].get("leader_agent_id")
            if b.get("leader") != leader:
                deny("blocked_untrusted_leader", "El historial no pertenece al líder configurado.")
            for k in keys:
                check_side_key(cfg, k, "attest_keys")
            ledger = Ledger(self.runtime, "live", cfg)
            try:
                if c.get("stats_key") or keys:
                    source = HifasSource(cfg, load_agent_key(DynamicEnv(self)), self.transport)
                    if c.get("stats_key"):
                        S.observe_head(ledger, s, leader, S.read_key(source, c["stats_key"]), time.time())
                    att = S.collect_attestations(source, keys, ledger, s)
                heads, seen = S.witnessed(ledger, s), S.seen_opens(ledger, s)
            finally:
                ledger.close()
        return S.verify_bundle(b, heads, att, seen)

    def verify_public_stats(self, log_id, leader=None):
        """Works without any hifas credential: the log is public."""
        from . import public_stats as PS
        from . import stats as S
        from .subaccounts import valid_agent
        from .trade_router import copy_strategies
        from .transport import TransportError
        PS.check_log_id(log_id, "public_log")
        if leader is not None and not valid_agent(leader):
            deny("blocked_allowlist", "Identificador de líder no válido.")
        cfg = self.executable(self.load_config())
        s = next((k for k, c in copy_strategies(cfg).items() if c.get("public_stats_log") == log_id), None)
        heads = seen = None
        if s:
            leader = cfg["copy_trading"].get("leader_agent_id")
            ledger = Ledger(self.runtime, "live", cfg)
            try:
                heads, seen = S.witnessed(ledger, s), S.seen_opens(ledger, s)
            finally:
                ledger.close()
        try:
            return PS.verify_public(PS.PublicLog(self.transport), log_id, leader, s, heads, seen)
        except TransportError as e:
            deny("blocked_source", f"No se pudo leer el registro público: {e}")

    def _start_leader(self, cancel):
        from .leader import leader_strategies
        from .leader_runtime import LeaderRuntime
        from .trade_venues import venue_for
        try:
            cfg = self.executable(self.load_config())
        except Blocked:
            return None
        if not leader_strategies(cfg):
            return None
        try:
            validate_config(cfg)
            source = HifasSource(cfg, load_agent_key(DynamicEnv(self)), self.transport)
            venues = {s: venue_for(a) for s, a in self._exchange_adapters(cfg).items()}
            self.leader_rt = LeaderRuntime(self.runtime, cfg, source, venues,
                                           lambda: not cancel.is_set() and not self.blocked_reason(True)).start()
            return self.leader_rt
        except Blocked as e:
            append_startup_audit(self.runtime, "live", e.decision, e.reason)
            return None

    def hifas_acl_export(self):
        from .subaccounts import export_hifas_acl
        with self.mutex:
            cfg = self.load_config() if self.config_path.exists() else {}
            return export_hifas_acl(cfg)

    def _testnet_check(self, kind):
        """The panel's connection test reads .env directly; keep it inside the testnet lock too."""
        from . import testnet as TN
        cfg = self.load_config()
        if TN.enabled(cfg) and kind in TN.ENV:
            from .exchanges import read_env_file
            cur = (read_env_file(self.env_path).get(TN.ENV[kind]) or "").rstrip("/")
            want = TN.resolve(cfg, kind, cur)
            if cur != want and (cur or (kind != "kraken_spot" and kind not in _MORE_KINDS)):
                deny("blocked_testnet", f"testnet activo: fija {TN.ENV[kind]}={want} o ejecuta 'zapi_bridge.py testnet enable'.")

    def test_exchange_account(self, adapter):
        """Prueba de conexión de solo lectura con Binance Futuros, Kraken Spot o Kraken Futures."""
        from .exchanges import adapter_class
        cls = adapter_class(adapter)
        if cls is None:
            deny("blocked_allowlist", "Adaptador de exchange no válido.")
        from .exchanges import require_enabled
        require_enabled(adapter)
        if adapter in _MORE_KINDS:
            from .check_keys import check_account
            from .testnet import enabled as _tn
            with self.mutex:
                self._testnet_check(adapter)
                return self.redact(check_account(adapter, self.env_path, testnet=_tn(self.load_config())))
        module = __import__("bridge." + adapter, fromlist=["check_account"])
        with self.mutex:
            self._testnet_check(adapter)
            return self.redact(module.check_account(self.env_path))

    def set_secret(self, name, value=None, clear=False, env_var=None):
        resolved = self.secret_key(name, env_var)
        with self.mutex:
            if not clear:
                rest = name == "rest" or name.startswith("rest:")
                minimum = 32 if rest or resolved.endswith(("_API_PASSPHRASE", "COINBASE_API_SECRET")) else 33
                if resolved.endswith("COINBASE_API_SECRET") and isinstance(value, str) and len(value) <= 8192:
                    from . import es256
                    try:
                        value = es256.to_pem(es256.load_key(value)).replace("\n", "\\n")
                    except ValueError as e:
                        deny("blocked_credentials", "Clave Ed25519 no admitida: crea una clave ECDSA en Coinbase CDP."
                             if str(e) == "ed25519" else "La clave privada de Coinbase no es una clave ECDSA válida.")
                if (not isinstance(value, str) or not value or len(value) > 8192
                        or any(ord(c) < minimum or ord(c) > 126 for c in value)):
                    deny("blocked_credentials", "La credencial está vacía o contiene caracteres no válidos.")
                if name == "telegram" and not TOKEN_RE.fullmatch(value):
                    deny("blocked_credentials", "La credencial de Telegram no tiene un formato válido.")
                if name in ("kraken_secret", "kraken_futures_secret"):
                    import base64
                    import binascii
                    try:
                        decoded = base64.b64decode(value, validate=True)
                    except (binascii.Error, ValueError):
                        decoded = b""
                    if not decoded:
                        deny("blocked_credentials", "El secreto de Kraken debe estar en base64, tal como lo entrega Kraken.")
                if name == "binance_proxy":
                    from urllib.parse import urlsplit
                    try:
                        p = urlsplit(value)
                        valid = p.scheme in ("http", "https") and bool(p.hostname) and not p.query and not p.fragment
                        _ = p.port
                    except ValueError:
                        valid = False
                    if not valid:
                        deny("blocked_allowlist", "BINANCE_PROXY_URL no es un proxy HTTP válido.")
            with self.cycle_lock():
                self._pause()
                env = self.read_local_env()
                key = resolved
                if name == "hifas":
                    env.pop(SECRETS["hifas"], None)
                    env.pop(READER_ENV, None)
                    if not clear and value.startswith("hct_"):
                        deny("blocked_credentials", "El token de confirmación hct_ va en " + CONFIRM_ENV + " dentro de .env.")
                    if not clear and value.startswith("hbr_"):
                        key = READER_ENV
                if clear:
                    env.pop(key, None)
                else:
                    env[key] = value
                env["BRIDGE_ENABLED"] = "false"
                self.write_local_env(env)

    # ---------- bloqueo y apagado ----------
    @contextmanager
    def cycle_lock(self):
        self.runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.runtime / "cycle.lock", os.O_CREAT | os.O_RDWR, 0o600)
        acquired = False
        try:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError:
                deny("blocked_concurrent", "Otra ejecución del puente está activa.")
            yield
        finally:
            if acquired and os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            os.close(fd)

    def _pause(self):
        atomic_write(self.stop_file, "STOP\n")
        try:
            env = self.read_local_env()
        except Blocked:
            return
        if self.env_path.exists():
            env["BRIDGE_ENABLED"] = "false"
            self.write_local_env(env)

    def pause(self):
        # La parada nunca espera a que termine una operación de red.
        atomic_write(self.stop_file, "STOP\n")
        self.watch_cancel.set()
        with self.mutex:
            self._pause()
            append_startup_audit(self.runtime, "control", "paused", "Puente detenido por el propietario.")

    def activate(self):
        with self.mutex:
            with self.cycle_lock():
                cfg = self.executable(self.load_config())
                validate_config(cfg)
                env = self.read_local_env()
                if not (env.get(READER_ENV) or env.get(SECRETS["hifas"])):
                    deny("blocked_credentials", "Guarda primero el token de lectura del puente (hbr_...).")
                load_agent_key(env)
                needed = {
                    "servicio_calendario": "calendar",
                    "servicio_github": "github",
                    "servicio_telegram": "telegram",
                }
                from .subaccounts import credential_prefix_for_service
                from .trade_router import stream_services
                for service in cfg["services"]:
                    if service in stream_services(cfg):
                        continue
                    prefix = credential_prefix_for_service(cfg, service)
                    pre = prefix + "_" if prefix else ""
                    name = needed.get(service)
                    if service == "servicio_webhook" and cfg.get("webhook_require_secret"):
                        name = "webhook"
                    if name and not env.get(SECRETS[name]):
                        deny("blocked_credentials", f"Falta la credencial local para {service}.")
                    options = cfg.get("service_adapters", {}).get(service, {})
                    if options.get("adapter") == "rest_api" and options.get("auth_type", "bearer") != "none":
                        if not env.get(options.get("secret_env_var", "REST_API_SECRET")):
                            deny("blocked_credentials", f"Falta la credencial local para {service}.")
                    if options.get("adapter") == "binance_spot":
                        if not env.get(pre + "BINANCE_API_KEY") or not env.get(pre + "BINANCE_API_SECRET"):
                            deny("blocked_credentials", f"Faltan las credenciales locales para {service}.")
                        from .binance import base_url
                        base_url(env)
                    if options.get("adapter") in ("binance_futures", "kraken_spot", "kraken_futures") + _MORE_KINDS:
                        from .exchanges import adapter_disabled
                        if adapter_disabled(options["adapter"]):
                            continue
                        if options["adapter"] in _MORE_KINDS:
                            from .testnet import enabled as _tn, guard_env
                            from types import SimpleNamespace
                            _X.credentials(options["adapter"], env, prefix)
                            _X.base_url(options["adapter"], guard_env(SimpleNamespace(cfg=cfg, service=service), env), _tn(cfg))
                            continue
                        module = __import__("bridge." + options["adapter"], fromlist=["credentials"])
                        module.credentials(env, prefix=prefix)
                        module.base_url(env)
                if "BRIDGE_ENABLED" in self.process_env and self.process_env.get("BRIDGE_ENABLED") != "true":
                    deny("blocked_kill_switch", "BRIDGE_ENABLED está desactivado en el entorno del proceso.")
                if not self.config_path.exists():
                    atomic_write(self.config_path, json.dumps(self.load_config(), ensure_ascii=False, indent=2) + "\n")
                env["BRIDGE_ENABLED"] = "true"
                self.write_local_env(env)
                if self.stop_file.exists():
                    self.stop_file.unlink()
                append_startup_audit(self.runtime, "control", "activated", "Puente activado por el propietario.")

    def blocked_reason(self, live=True):
        if self.stop_file.exists():
            return "El interruptor de parada está activo."
        if live:
            try:
                if self.environment().get("BRIDGE_ENABLED") != "true":
                    return "BRIDGE_ENABLED no está activado."
            except Blocked as e:
                return e.reason
        return None

    # ---------- ejecución ----------
    def run_once(self, live=False, baseline=False):
        mode = "live" if live else "dry-run"
        try:
            with self.cycle_lock():
                if live:
                    reason = self.blocked_reason(True)
                    if reason:
                        deny("blocked_kill_switch", reason)
                cfg = self.executable(self.load_config())
                validate_config(cfg)
                env = DynamicEnv(self)
                if not (env.get(READER_ENV) or env.get(SECRETS["hifas"])):
                    deny("blocked_credentials", "Falta el token de lectura del puente (hbr_...).")
                key = load_agent_key(env)
                source = HifasSource(cfg, key, self.transport)
                services = cfg["services"]
                if baseline:
                    return self._baseline(cfg, source, env, live)
                if live:
                    adapters = {}
                    stop = str(self.stop_file)
                    if "servicio_calendario" in services:
                        adapters["servicio_calendario"] = GoogleCalendarAdapter(
                            cfg, self.transport, env.get(SECRETS["calendar"]), env=env, live=True, stop_file=stop)
                    if "servicio_github" in services:
                        adapters["servicio_github"] = GitHubIssuesAdapter(
                            cfg, self.transport, env.get(SECRETS["github"]), env=env, live=True, stop_file=stop)
                    if "servicio_telegram" in services:
                        adapters["servicio_telegram"] = TelegramAdapter(
                            cfg, self.transport, env=env, live=True, stop_file=stop)
                    if "servicio_webhook" in services:
                        adapters["servicio_webhook"] = WebhookAdapter(
                            cfg, self.webhook_transport, env=env, live=True, stop_file=stop)
                    ledger = Ledger(self.runtime, "live", cfg)
                    results = []
                    try:
                        from .rest import RestAdapter
                        from .binance import BinanceAdapter
                        from .trade_router import stream_services
                        streams = stream_services(cfg)
                        for service in services:
                            if service in streams:
                                continue
                            kind = cfg.get("service_adapters", {}).get(service, {}).get("adapter")
                            if kind == "rest_api":
                                adapters[service] = RestAdapter(cfg, service, env=env, live=True, stop_file=stop)
                            elif kind == "binance_spot":
                                adapters[service] = BinanceAdapter(
                                    cfg, service, env_path=self.env_path, env=env, live=True,
                                    stop_file=stop, ledger=ledger)
                            elif kind in ("binance_futures", "kraken_spot", "kraken_futures") + _MORE_KINDS:
                                from .exchanges import UnavailableAdapter, adapter_class, adapter_disabled
                                if adapter_disabled(kind):
                                    adapters[service] = UnavailableAdapter(kind, service)
                                    continue
                                adapters[service] = adapter_class(kind)(
                                    cfg, service, env_path=self.env_path, env=env, live=True,
                                    stop_file=stop, ledger=ledger)
                        bridge = Bridge(cfg, source, ledger, adapters, env=env, live=True, stop_file=stop)
                        results += bridge.monitor()
                        for service in services:
                            if self.blocked_reason(True):
                                results.append(ledger.audit("blocked_kill_switch", service=service,
                                                            reason="El puente está detenido."))
                                break
                            results.append(bridge.sync(service))
                    finally:
                        ledger.close()
                    result = {"mode": mode, "results": results, "operations": []}
                else:
                    result = self._dry_run(cfg, source)
        except Blocked as e:
            event = {"mode": mode, "decision": e.decision, "reason": e.reason}
            append_startup_audit(self.runtime, mode, e.decision, e.reason)
            result = {"mode": mode, "results": [event], "operations": []}
        except TransportError:
            event = {"mode": mode, "decision": "blocked_source", "reason": "Error de comunicación."}
            append_startup_audit(self.runtime, mode, event["decision"], event["reason"])
            result = {"mode": mode, "results": [event], "operations": []}
        result = self.redact(result)
        self.last_result = result
        return result

    def _dry_run(self, cfg, source):
        """Simula sobre una copia temporal del registro real; no consume revisiones."""
        with tempfile.TemporaryDirectory(prefix="zapi-dry-") as tmp:
            tmp = Path(tmp)
            live_path = self.runtime / "ledger-live.sqlite3"
            if live_path.exists():
                src = sqlite3.connect(str(live_path), timeout=10)
                dst = sqlite3.connect(str(tmp / "ledger-dry-run.sqlite3"), timeout=10)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
            ledger = Ledger(tmp, "dry-run", cfg)
            try:
                adapters = {s: DryRunAdapter(s, cfg, ledger=ledger, env_path=self.env_path)
                            for s in cfg["services"]}
                bridge = Bridge(cfg, source, ledger, adapters, env={}, live=False)
                results = bridge.monitor() + [bridge.sync(s) for s in cfg["services"]]
                operations = [{"service": s, **op} for s, a in adapters.items() for op in a.operations]
            finally:
                ledger.close()
            audit = tmp / "audit.jsonl"
            if audit.exists():
                for line in audit.read_text(encoding="utf-8").splitlines():
                    event = json.loads(line)
                    if event.get("decision") == "poll":
                        continue
                    self._append_event(event)
        return {"mode": "dry-run", "results": results, "operations": operations}

    def _append_event(self, event):
        self.runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.runtime / "audit.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (json.dumps(self.redact(event), ensure_ascii=False) + "\n").encode("utf-8"))
        finally:
            os.close(fd)

    def _baseline(self, cfg, source, env, live):
        if not live:
            deny("blocked_allowlist", "El punto de partida requiere modo real y el puente activado.")
        ledger = Ledger(self.runtime, "live", cfg)
        try:
            bridge = Bridge(cfg, source, ledger, {}, env=env, live=True, stop_file=str(self.stop_file))
            results = [bridge.baseline(s) for s in cfg["services"]]
        finally:
            ledger.close()
        return {"mode": "live", "results": results, "operations": []}

    def sample(self):
        """Demostración completamente local, sin red y sin credenciales."""
        cfg = self.normalize(sample_config())
        cfg["services"] = list(SERVICES)
        cfg = self.executable(cfg)
        states = {}
        class SampleSource:
            def read(inner, service):
                return copy.deepcopy(states.get(service))
        output = []
        with tempfile.TemporaryDirectory(prefix="zapi-sample-") as tmp:
            ledger = Ledger(tmp, "dry-run", cfg)
            try:
                adapters = {s: DryRunAdapter(s, cfg) for s in SERVICES}
                bridge = Bridge(cfg, SampleSource(), ledger, adapters, env={}, live=False)
                for service in SERVICES:
                    meta = ("2027-01-05T10:00:00-05:00/2027-01-05T11:00:00-05:00"
                            if service == "servicio_calendario" else "demostracion")
                    rec = json.dumps({"title": "Ejemplo ZAPI", "detail": "Simulación local sin conexión",
                                      "meta": meta}, ensure_ascii=False, separators=(",", ":"))
                    ob = dict(service=service, revision=1, request_id="ejemplo_1", objective="crear",
                              record=rec, present=True, previous_revision=0, previous_record="(ausente)",
                              action_applied="crear")
                    states[service] = dict(service=service, present=True, record=rec, revision=1,
                                           last_confirmed_request_id="ejemplo_1", outbox=ob)
                # El límite global es 3 por minuto: usar un reloj simulado para mostrar los cuatro.
                for index, service in enumerate(SERVICES):
                    bridge.clock = lambda index=index: 1000 + index * 61
                    event = bridge.sync(service)
                    output.append({**event, "mode": "sample"})
            finally:
                ledger.close()
        return {"mode": "sample", "results": output, "operations": []}

    def test_binance_account(self):
        """Prueba de conexión de solo lectura con Binance (GET /api/v3/account)."""
        from .binance import check_account
        with self.mutex:
            self._testnet_check("binance_spot")
            return self.redact(check_account(self.env_path))

    def detect_telegram(self):
        with self.mutex:
            cfg = self.load_config()
            channel = cfg.get("telegram_channel")
            if not isinstance(channel, str) or not re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{4,31}", channel):
                deny("blocked_allowlist", "Guarda primero un canal de Telegram válido.")
            token = self.read_local_env().get(SECRETS["telegram"])
            if not token or not TOKEN_RE.fullmatch(token):
                deny("blocked_credentials", "Guarda primero el token local de Telegram.")

            def call(method, body):
                try:
                    out = self.transport.request("POST", f"https://api.telegram.org/bot{token}/{method}",
                                                 headers={}, body=body)
                except Exception:
                    raise TransportError(None, "No se pudo verificar Telegram.") from None
                if not isinstance(out, dict) or out.get("ok") is not True or not isinstance(out.get("result"), dict):
                    deny("blocked_allowlist", "Telegram no confirmó el canal o el bot.")
                return out["result"]

            me = call("getMe", {})
            chat = call("getChat", {"chat_id": channel})
            if (me.get("is_bot") is not True or type(me.get("id")) is not int
                    or str(me["id"]) != token.split(":", 1)[0]):
                deny("blocked_allowlist", "Telegram no confirmó el bot.")
            if (chat.get("type") != "channel" or type(chat.get("id")) is not int
                    or str(chat.get("username", "")).lower() != channel[1:].lower()):
                deny("blocked_allowlist", "Telegram no confirmó el canal público.")
            cfg["telegram_chat_id"] = chat["id"]
            cfg["telegram_bot_id"] = me["id"]
            cfg["telegram_custom"] = True
            return self.save_config(cfg)

    # ---------- vigilancia ----------
    def watch(self, live=False, interval=30, max_cycles=None, cancel=None, wait=None, log=None):
        validate_interval(interval)
        if max_cycles is not None and (type(max_cycles) is not int or max_cycles < 1):
            deny("blocked_allowlist", "max-cycles debe ser un entero positivo.")
        cancel = threading.Event() if cancel is None else cancel
        wait = cancel.wait if wait is None else wait
        log = (lambda message: None) if log is None else log
        leader = self._start_leader(cancel) if live and not self.blocked_reason(True) else None
        try:
            return self._watch_loop(live, interval, max_cycles, cancel, wait, log)
        finally:
            if leader:
                leader.stop()
                self.leader_rt = None

    def _watch_loop(self, live, interval, max_cycles, cancel, wait, log):
        cycles = 0
        results = []
        while not cancel.is_set():
            reason = self.blocked_reason(live)
            if reason:
                log("Vigilancia detenida: " + reason)
                break
            result = self.run_once(live=live)
            cycles += 1
            results.append(result)
            # Conservar solo el último resultado para no acumular memoria.
            results = results[-1:]
            for event in result["results"]:
                log(" | ".join(str(x) for x in (
                    event.get("mode", result["mode"]), event.get("service") or "-",
                    event.get("decision"), event.get("reason") or "") if x != ""))
            if self.blocked_reason(live):
                log("Vigilancia detenida: " + self.blocked_reason(live))
                break
            if max_cycles is not None and cycles >= max_cycles:
                break
            # Esperar en tramos cortos para detectar también una parada externa.
            remaining = float(interval)
            while remaining > 0 and not cancel.is_set():
                step = min(1.0, remaining)
                wait(step)
                remaining -= step
                if self.blocked_reason(live):
                    break
                # El selector de la interfaz puede cambiar el intervalo entre ciclos.
            if cancel.is_set():
                break
            try:
                if self.watch_thread is threading.current_thread():
                    interval = validate_interval(self.load_config().get("watch_interval", interval))
            except Blocked:
                break
        return {"cycles": cycles, "last": results[-1] if results else None}

    def watching(self):
        return self.watch_thread is not None and self.watch_thread.is_alive()

    def start_watch(self, live=True, interval=None):
        with self.mutex:
            if self.watching():
                deny("blocked_concurrent", "La vigilancia ya está activa.")
            cfg = self.load_config()
            interval = validate_interval(cfg.get("watch_interval", 30) if interval is None else interval)
            reason = self.blocked_reason(live)
            if reason:
                deny("blocked_kill_switch", reason)
            validate_config(self.executable(cfg))
            env = self.read_local_env()
            if not (env.get(READER_ENV) or env.get(SECRETS["hifas"])):
                deny("blocked_credentials", "Falta el token de lectura del puente (hbr_...).")
            load_agent_key(env)
            self.watch_cancel = threading.Event()
            self.watch_mode = "live" if live else "dry-run"

            def worker():
                try:
                    self.watch(live=live, interval=interval, cancel=self.watch_cancel)
                except Exception:
                    append_startup_audit(self.runtime, self.watch_mode or "control",
                                         "blocked_internal", "La vigilancia se detuvo por un error interno.")
            self.watch_thread = threading.Thread(target=worker, name="zapi-watch", daemon=True)
            self.watch_thread.start()

    def stop_watch(self):
        self.watch_cancel.set()

    def set_interval(self, interval):
        interval = validate_interval(interval)
        with self.mutex:
            cfg = self.load_config()
            cfg["watch_interval"] = interval
            atomic_write(self.config_path, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")

    def events(self, limit=100):
        path = self.runtime / "audit.jsonl"
        if not path.exists():
            return []
        try:
            with path.open("rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 512 * 1024))
                raw = f.read()
            lines = raw.decode("utf-8", "replace").splitlines()
        except OSError:
            return []
        out = []
        for line in reversed(lines):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("decision") in ("poll", "baseline_poll"):
                continue
            item = {k: e.get(k) for k in (
                "at", "mode", "service", "action", "revision", "decision", "external_id", "reason")}
            for k in ("proposed_by", "confirmed_by", "reason_code", "simulated"):
                if e.get(k) is not None:
                    item[k] = e[k]
            out.append(item)
            if len(out) >= limit:
                break

        # Completar la operación y el ID externo de los eventos repetidos desde SQLite.
        ledger_info = {}
        dbpath = self.runtime / "ledger-live.sqlite3"
        if dbpath.exists():
            try:
                db = sqlite3.connect(str(dbpath), timeout=5)
                try:
                    for service, revision, action, external in db.execute(
                            "SELECT service, revision, action, external_id FROM entries"):
                        ledger_info[(service, revision)] = (action, external)
                finally:
                    db.close()
            except sqlite3.Error:
                pass
        for e in out:
            if e["mode"] == "live" and (e["service"], e["revision"]) in ledger_info:
                action, external = ledger_info[(e["service"], e["revision"])]
                if not e["action"]:
                    e["action"] = action
                if not e["external_id"] and e["decision"] == "skipped_already_synced":
                    e["external_id"] = external
        return self.redact(out)

    def status(self):
        cfg = self.load_config()
        env = self.read_local_env()
        secrets_status = {name: {"configured": bool(env.get(key) or (name == "hifas" and env.get(READER_ENV)))}
                          for name, key in SECRETS.items()}
        for name, key in (("binance_key", "BINANCE_API_KEY"), ("binance_secret", "BINANCE_API_SECRET"),
                          ("binance_proxy", "BINANCE_PROXY_URL")):
            secrets_status[name] = {"configured": bool(env.get(key))}
        for name, key in EXCHANGE_SECRETS.items():
            secrets_status[name] = {"configured": bool(env.get(key))}
        from .binance_futures import DEFAULT_BASE_URL as BF_DEFAULT
        from .kraken_spot import DEFAULT_BASE_URL as KS_DEFAULT
        from .kraken_futures import DEFAULT_BASE_URL as KF_DEFAULT
        exchange_connections = {
            "binance_futures": {"base_url": env.get("BINANCE_FUTURES_BASE_URL") or BF_DEFAULT},
            "kraken_spot": {"base_url": env.get("KRAKEN_BASE_URL") or KS_DEFAULT},
            "kraken_futures": {"base_url": env.get("KRAKEN_FUTURES_BASE_URL") or KF_DEFAULT},
            **{k: {"base_url": env.get(_X.URL_ENV[k]) or v[2]} for k, v in _X.KINDS.items()},
        }
        rest_services = {"servicio_rest"} | {
            s for s, o in cfg.get("service_adapters", {}).items() if o.get("adapter") == "rest_api"}
        for service in rest_services:
            options = cfg.get("service_adapters", {}).get(service, {})
            key = options.get("secret_env_var", "REST_API_SECRET")
            name = "rest" if service == "servicio_rest" else "rest:" + service
            secrets_status[name] = {"configured": bool(env.get(key))}
        from .binance import DEFAULT_BASE_URL
        return self.redact({
            "version": VERSION,
            "disabled_adapters": list(__import__("bridge.exchanges", fromlist=["UNVERIFIED_ADAPTERS"]).UNVERIFIED_ADAPTERS),
            "binance_connection": {"base_url": env.get("BINANCE_BASE_URL") or DEFAULT_BASE_URL},
            "exchange_connections": exchange_connections,
            "config": cfg,
            "saved": self.config_path.exists(),
            "active": self.blocked_reason(True) is None,
            "stopped": self.stop_file.exists(),
            "watching": self.watching(),
            "watch_mode": self.watch_mode if self.watching() else None,
            "secrets": secrets_status,
            "events": self.events(),
            "last_result": self.last_result,
        })

    def close(self):
        self.watch_cancel.set()
        if self.watch_thread is not None and self.watch_thread is not threading.current_thread():
            self.watch_thread.join(timeout=2)
