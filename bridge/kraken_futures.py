"""Adaptador Kraken Futures (kraken_futures) con autenticación local Authent (HMAC-SHA512) y límites de riesgo."""
import base64
import hashlib
import hmac
import re
import time
from decimal import localcontext
from urllib.parse import urlencode

from .exchanges import (USER_AGENT, OrderStore, balance_number, balance_text, check_base_url, check_bool,
                        check_cap, check_leverage_cap, check_list, check_order_leverage, client_id,
                        decimal_text, decode_b64_secret, http_request, next_nonce, number, parse_record,
                        proxy_map, read_env_file, scrub, scrub_result, valid_credential)
from .security import Blocked, deny, require_live
from .testnet import guard_env
from .transport import TransportError

KIND = "kraken_futures"
DEFAULT_BASE_URL = "https://demo-futures.kraken.com"
PRODUCTION_HOST = "futures.kraken.com"
ALLOWED_HOSTS = {"demo-futures.kraken.com", "futures.kraken.com"}
CONFIG_KEYS = {"adapter", "allowed_symbols", "allowed_sides", "allowed_order_types", "max_notional_usd",
               "max_leverage", "test_mode", "credential_prefix"}
ORDER_FIELDS = {"symbol", "side", "orderType", "size", "limitPrice", "notional_usd", "leverage", "reduceOnly",
                "entry_price", "stop_loss", "risk_pct", "equity_pct", "close_pct"}
PREFIX = "/derivatives"
ACCOUNTS = PREFIX + "/api/v3/accounts"
SENDORDER = PREFIX + "/api/v3/sendorder"
CANCELORDER = PREFIX + "/api/v3/cancelorder"
OPENORDERS = PREFIX + "/api/v3/openorders"
ENDPOINTS = {("POST", SENDORDER), ("POST", CANCELORDER), ("GET", OPENORDERS), ("GET", ACCOUNTS)}
SYMBOL_RE = re.compile(r"[A-Z0-9_]{3,30}")
ORDER_ID_RE = re.compile(r"[A-Za-z0-9-]{5,64}")
LABEL = "Kraken Futures"
TEST_MESSAGE = ("Orden validada localmente (límites de riesgo) y autenticación firmada verificada con "
                "GET /derivatives/api/v3/accounts; no se envió ninguna orden. Kraken Futures no tiene endpoint "
                "de prueba en producción. Con Kraken Demo Futures (demo-futures.kraken.com) puedes ejecutar "
                "sendorder completo con test_mode=false usando fondos de demostración.")
TEST_MESSAGE_EN = ("Order validated locally (risk limits) and signed authentication verified with "
                   "GET /derivatives/api/v3/accounts; no order was sent. Kraken Futures has no test endpoint "
                   "on production. With Kraken Demo Futures (demo-futures.kraken.com) you can run the full "
                   "sendorder with test_mode=false using demo funds.")


def client_order_id(service, revision):
    return client_id("zapikf_", service, revision)


def validate_config_options(c):
    if not isinstance(c, dict):
        deny("blocked_allowlist", "Configuración de Kraken Futures no válida.")
    unknown = set(c) - CONFIG_KEYS
    if unknown:
        deny("blocked_allowlist", "Campos de Kraken Futures no permitidos: " + ", ".join(sorted(map(str, unknown))))
    symbols = c.get("allowed_symbols")
    if not isinstance(symbols, list) or not symbols or len(symbols) > 50:
        deny("blocked_risk", "Kraken Futures requiere una lista allowed_symbols no vacía.")
    for s in symbols:
        if not isinstance(s, str) or not SYMBOL_RE.fullmatch(s.upper()):
            deny("blocked_risk", "Símbolo de Kraken Futures no válido.")
    if len({s.upper() for s in symbols}) != len(symbols):
        deny("blocked_risk", "allowed_symbols contiene duplicados.")
    check_list(c, "allowed_sides", ["buy", "sell"], ("buy", "sell"), LABEL, lower=True)
    check_list(c, "allowed_order_types", ["mkt", "lmt"], ("mkt", "lmt"), LABEL, lower=True)
    check_cap(c, "max_notional_usd", 15.0)
    check_leverage_cap(c)
    check_bool(c, "test_mode", True)
    from .exchanges import check_credential_prefix
    check_credential_prefix(c)
    return c


def sanitize_order(raw):
    obj = parse_record(raw, LABEL)
    if set(obj) - ORDER_FIELDS:
        deny("blocked_risk", "La orden de Kraken Futures contiene campos no permitidos.")
    return obj


def base_url(env):
    return check_base_url(env.get("KRAKEN_FUTURES_BASE_URL") or DEFAULT_BASE_URL, "KRAKEN_FUTURES_BASE_URL",
                          ALLOWED_HOSTS)


def credentials(env, prefix=None):
    k_name = f"{prefix}_KRAKEN_FUTURES_API_KEY" if prefix else "KRAKEN_FUTURES_API_KEY"
    s_name = f"{prefix}_KRAKEN_FUTURES_API_SECRET" if prefix else "KRAKEN_FUTURES_API_SECRET"
    key, secret = env.get(k_name), env.get(s_name)
    if not valid_credential(key):
        deny("blocked_credentials", f"Falta {k_name} válido en el archivo local .env.")
    decode_b64_secret(secret, s_name)
    return key, secret


def authent(post_data, nonce, endpoint_path, secret):
    if endpoint_path.startswith(PREFIX):
        endpoint_path = endpoint_path[len(PREFIX):]
    concat = post_data + nonce + endpoint_path
    sha256_hash = hashlib.sha256(concat.encode("utf-8")).digest()
    return base64.b64encode(hmac.new(base64.b64decode(secret), sha256_hash, hashlib.sha512).digest()).decode("ascii")


def validate_order(c, order, service, revision):
    validate_config_options(c)
    if not isinstance(order, dict):
        deny("blocked_risk", "Orden de Kraken Futures no válida.")
    if set(order) - ORDER_FIELDS:
        deny("blocked_risk", "La orden de Kraken Futures contiene campos no permitidos.")
    symbol = order.get("symbol")
    if not isinstance(symbol, str) or symbol.upper() not in {s.upper() for s in c["allowed_symbols"]}:
        deny("blocked_risk", "Símbolo no permitido por la configuración local de Kraken Futures.")
    side, kind = order.get("side"), order.get("orderType")
    sides = check_list(c, "allowed_sides", ["buy", "sell"], ("buy", "sell"), LABEL, lower=True)
    types = check_list(c, "allowed_order_types", ["mkt", "lmt"], ("mkt", "lmt"), LABEL, lower=True)
    if not isinstance(side, str) or side.lower() not in sides:
        deny("blocked_risk", "Lado de la orden no permitido por la configuración local de Kraken Futures.")
    if not isinstance(kind, str) or kind.lower() not in types:
        deny("blocked_risk", "Tipo de orden no permitido por la configuración local de Kraken Futures.")
    side, kind = side.lower(), kind.lower()
    leverage = check_order_leverage(order, check_leverage_cap(c))
    reduce_only = order.get("reduceOnly", False)
    if type(reduce_only) is not bool:
        deny("blocked_risk", "reduceOnly debe ser verdadero o falso.")
    if "size" not in order:
        deny("blocked_risk", "La orden de Kraken Futures requiere size.")
    size = number(order["size"], "size")
    params = {"orderType": kind, "symbol": symbol.upper(), "side": side, "size": decimal_text(size)}
    if kind == "lmt":
        if "limitPrice" not in order or "notional_usd" in order:
            deny("blocked_risk", "No se puede verificar el importe: una orden lmt requiere size y limitPrice.")
        price = number(order["limitPrice"], "limitPrice")
        with localcontext() as ctx:
            ctx.prec = 100
            notional = size * price
        params["limitPrice"] = decimal_text(price)
    else:
        if "limitPrice" in order:
            deny("blocked_risk", "Una orden mkt no admite limitPrice.")
        if "notional_usd" not in order:
            deny("blocked_risk", "No se puede verificar el importe: una orden mkt requiere notional_usd.")
        notional = number(order["notional_usd"], "notional_usd")
    cap = check_cap(c, "max_notional_usd", 15.0)
    if notional > cap:
        deny("blocked_risk", f"El importe de la orden ({decimal_text(notional)} USD) supera el máximo local de {decimal_text(cap)} USD.")
    if reduce_only:
        params["reduceOnly"] = "true"
    params["cliOrdId"] = client_order_id(service, revision)
    return params, notional, leverage


class KrakenFuturesAdapter:
    kind = KIND

    def __init__(self, cfg, service="servicio_kraken_futures", env_path=None, env=None, live=False,
                 stop_file=None, ledger=None, clock=time.time):
        from .security import validate_config
        self.cfg = validate_config(cfg)
        self.service = service
        if service not in cfg["services"] or cfg.get("service_adapters", {}).get(service, {}).get("adapter") != KIND:
            deny("blocked_allowlist", "Servicio Kraken Futures no habilitado.")
        self.env_path = env_path
        self.env = {} if env is None else env
        self.live = live
        self.stop_file = stop_file
        self.clock = clock
        self.store = OrderStore(ledger, "kraken_futures_orders")
        self.message = None
        self.approval_state = None

    def _config(self):
        return validate_config_options(self.cfg["service_adapters"][self.service])

    def _guard(self):
        require_live(self.env, self.live, self.stop_file)
        if self.approval_state is None:
            deny("blocked_integrity", "Falta verificar la aprobación de la orden de Kraken Futures.")
        from .policy import check_policy
        check_policy(self.cfg, self.service, self.approval_state)

    def _get(self, cid):
        return self.store.get(cid, self.service)

    def _put(self, data):
        self.store.put(data, self.service)

    def check_account(self):
        return check_account(self.env_path, clock=self.clock)

    def _env(self):
        from .subaccounts import credential_prefix_for_service
        env = guard_env(self, read_env_file(self.env_path))
        credentials(env, prefix=credential_prefix_for_service(self.cfg, self.service))
        base_url(env)
        return env

    def _private(self, method, path, params):
        if (method, path) not in ENDPOINTS:
            deny("blocked_allowlist", "Endpoint de Kraken Futures no permitido.")
        from .subaccounts import credential_prefix_for_service
        env = guard_env(self, read_env_file(self.env_path))
        key, secret = credentials(env, prefix=credential_prefix_for_service(self.cfg, self.service))
        nonce = next_nonce(self.clock)
        post_data = urlencode(params)
        signature = authent(post_data, nonce, path, secret)
        headers = {"APIKey": key, "Nonce": nonce, "Authent": signature, "Accept": "application/json",
                   "User-Agent": USER_AGENT}
        url = base_url(env) + path
        data = None
        if method == "POST":
            data = post_data.encode("ascii")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif post_data:
            url += "?" + post_data
        status, result, _ = http_request(method, url, headers, data, proxy_map(env))
        if status is None or not 200 <= status < 300 or not isinstance(result, dict):
            detail = ""
            if isinstance(result, dict) and isinstance(result.get("error"), str):
                detail = ": " + scrub(result["error"], [key, secret, signature])
            http = f" (HTTP {status})" if status is not None else ""
            raise TransportError(None, "Kraken Futures no completó la operación" + http + detail)
        if result.get("result") != "success":
            detail = result.get("error") if isinstance(result.get("error"), str) else ""
            raise TransportError(None, "Kraken Futures rechazó la operación"
                                 + (": " + scrub(detail, [key, secret, signature]) if detail else "."))
        return result

    def _request(self, method, path, params):
        self._guard()
        if (method, path) not in ENDPOINTS:
            deny("blocked_allowlist", "Endpoint de Kraken Futures no permitido.")
        test = self._config().get("test_mode", True)
        if test and path in (SENDORDER, CANCELORDER):
            deny("blocked_risk", "El modo de prueba de Kraken Futures nunca envía ni cancela órdenes.")
        self._guard()
        return self._private(method, path, params)

    def _check_ob(self, ob):
        if not isinstance(ob, dict) or ob.get("service") != self.service:
            deny("blocked_integrity", "Operación de Kraken Futures incoherente.")

    def _order(self, ob):
        self._check_ob(ob)
        if ob.get("objective") != "crear" or ob.get("action_applied") != "crear":
            deny("blocked_risk", "Kraken Futures solo crea órdenes con crear; para cancelar usa eliminar o deshacer.")
        return validate_order(self._config(), sanitize_order(ob.get("record")), self.service, ob.get("revision"))

    def _cancel_target(self, external_id, ob):
        self._check_ob(ob)
        if ob.get("objective") not in ("eliminar", "deshacer"):
            deny("blocked_risk", "Operación de cancelación de Kraken Futures no válida.")
        stored = self._get(external_id)
        if stored is None:
            deny("blocked_integrity", "No hay una orden local de Kraken Futures que corresponda a esta cancelación.")
        if stored["symbol"] not in {s.upper() for s in self._config()["allowed_symbols"]}:
            deny("blocked_risk", "El símbolo de la orden que se desea cancelar ya no está permitido.")
        return stored

    def preflight_order(self, action, external_id, record, ob, state):
        self.approval_state = state
        self.message = None
        self.preflight(action, external_id, record, ob)

    def preflight(self, action, external_id, record, ob):
        self._guard()
        if action == "crear":
            params, _, _ = self._order(ob)
            if self._get(params["cliOrdId"]) is not None:
                deny("blocked_replay", "Esta orden de Kraken Futures ya fue enviada; no se repite.")
            self._env()
        elif action == "eliminar":
            stored = self._cancel_target(external_id, ob)
            if not stored["test_mode"] and stored["order_type"] == "lmt":
                self._check_cancel_environment(stored)
                self._env()
        else:
            deny("blocked_risk", "Kraken Futures no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def _check_cancel_environment(self, stored):
        if self._config().get("test_mode", True) != stored["test_mode"]:
            deny("blocked_risk", "La orden se creó en otro modo de Kraken Futures; restaura ese modo para cancelarla.")
        if base_url(guard_env(self, read_env_file(self.env_path))) != stored["base_url"]:
            deny("blocked_risk", "La orden pertenece a otro servidor de Kraken Futures; no se cancela.")

    def create(self, record, ob):
        self._guard()
        params, notional, leverage = self._order(ob)
        if record != sanitize_order(ob["record"]):
            deny("blocked_integrity", "La orden de Kraken Futures no coincide con HEL.")
        cid = params["cliOrdId"]
        if self._get(cid) is not None:
            deny("blocked_replay", "Esta orden de Kraken Futures ya fue enviada; no se repite.")
        env = self._env()
        test = self._config().get("test_mode", True)
        stored = {"client_order_id": cid, "order_id": None, "symbol": params["symbol"], "side": params["side"],
                  "order_type": params["orderType"], "test_mode": test, "base_url": base_url(env),
                  "status": "SENDING", "notional_usd": decimal_text(notional)}
        self._put(stored)
        if test:
            # Solo lectura: verifica la autenticación firmada sin enviar la orden.
            self._request("GET", ACCOUNTS, {})
            stored["status"] = "VALIDATED_LOCALLY"
            self.message = TEST_MESSAGE
            self._put(stored)
            return cid
        result = self._request("POST", SENDORDER, params)
        send = result.get("sendStatus")
        if not isinstance(send, dict) or send.get("status") != "placed":
            status = send.get("status") if isinstance(send, dict) else None
            stored["status"] = "REJECTED"
            self._put(stored)
            raise TransportError(None, "Kraken Futures no colocó la orden"
                                 + (f" ({scrub(status, [])})" if isinstance(status, str) else "") + ".")
        oid = send.get("order_id")
        if not isinstance(oid, str) or not ORDER_ID_RE.fullmatch(oid):
            raise TransportError(None, "Kraken Futures devolvió una orden con identificador inesperado.")
        stored["order_id"] = oid
        stored["status"] = "PLACED"
        self.message = "Orden Kraken Futures enviada."
        self._put(stored)
        return cid

    def update(self, external_id, record, ob):
        deny("blocked_risk", "Kraken Futures no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def restore(self, external_id, record, ob):
        deny("blocked_risk", "Kraken Futures no vuelve a crear una orden mediante deshacer; crea una orden nueva.")

    def delete(self, external_id, ob):
        self._guard()
        stored = self._cancel_target(external_id, ob)
        if stored["test_mode"]:
            self.message = "Orden de prueba: solo fue validada localmente; no existe una orden abierta que cancelar."
            return external_id
        if stored["order_type"] == "mkt":
            self.message = "Orden de mercado: no se cancela ni se revierte automáticamente."
            return external_id
        self._check_cancel_environment(stored)
        opened = self._request("GET", OPENORDERS, {})
        orders = opened.get("openOrders")
        if not isinstance(orders, list):
            raise TransportError(None, "No se pudo verificar si la orden de Kraken Futures sigue abierta.")
        match = None
        for o in orders:
            if isinstance(o, dict) and (o.get("cliOrdId") == stored["client_order_id"]
                                        or (stored.get("order_id") and o.get("order_id") == stored["order_id"])):
                match = o
                break
        if match is None:
            self.message = "La orden ya no está abierta (ejecutada o cancelada); no se envió una cancelación."
            return external_id
        result = self._request("POST", CANCELORDER, {"cliOrdId": stored["client_order_id"]})
        cancel = result.get("cancelStatus")
        if not isinstance(cancel, dict) or cancel.get("status") != "cancelled":
            raise TransportError(None, "Kraken Futures no confirmó la cancelación.")
        stored["status"] = "CANCELED"
        self._put(stored)
        self.message = "Orden abierta de Kraken Futures cancelada."
        return external_id

    def preview(self, action, external_id, ob):
        c = self._config()
        base = base_url(guard_env(self, read_env_file(self.env_path)))
        test = c.get("test_mode", True)
        if action == "crear":
            params, notional, leverage = self._order(ob)
            out = {"adapter": KIND, "url": (base + ACCOUNTS) if test else base + SENDORDER,
                   "method": "GET" if test else "POST", "auth_type": "kraken_futures_authent",
                   "test_mode": test, "notional_usd": decimal_text(notional),
                   "payload": None if test else params}
            if test:
                out["validated_order"] = params
                out["message"] = TEST_MESSAGE
            if leverage is not None:
                out["leverage"] = leverage
            return out
        if action == "eliminar":
            stored = self._get(external_id)
            if stored is None:
                deny("blocked_integrity", "No hay una orden local de Kraken Futures que corresponda a esta cancelación.")
            self._cancel_target(external_id, ob)
            if stored["test_mode"] or stored["order_type"] == "mkt":
                msg = ("Orden de prueba: no existe una orden abierta que cancelar." if stored["test_mode"]
                       else "Orden de mercado: no se cancela ni se revierte automáticamente.")
                return {"adapter": KIND, "url": None, "method": None, "auth_type": "kraken_futures_authent",
                        "test_mode": test, "message": msg, "payload": None}
            if test != stored["test_mode"] or base != stored["base_url"]:
                deny("blocked_risk", "La orden pertenece a otro modo o servidor de Kraken Futures.")
            return {"adapter": KIND, "url": base + CANCELORDER, "method": "POST",
                    "auth_type": "kraken_futures_authent", "test_mode": test,
                    "payload": {"cliOrdId": stored["client_order_id"]},
                    "message": "Antes de cancelar se consultarán las órdenes abiertas."}
        deny("blocked_risk", "Kraken Futures no admite actualizar órdenes; cancela la orden y crea una nueva.")


def _accounts_summary(result, secrets):
    accounts = result.get("accounts")
    summaries = []
    if isinstance(accounts, dict):
        for name, acc in list(accounts.items())[:20]:
            if not isinstance(acc, dict):
                continue
            item = {"account": scrub(str(name)[:40], secrets)}
            if isinstance(acc.get("type"), str):
                item["type"] = scrub(acc["type"][:30], secrets)
            for field in ("portfolioValue", "collateralValue", "availableMargin", "pnl", "balanceValue"):
                if field in acc and balance_text(acc.get(field)) is not None:
                    item[field] = balance_text(acc.get(field))
            balances = {}
            for source in ("balances", "currencies"):
                values = acc.get(source)
                if isinstance(values, dict):
                    for cur, val in values.items():
                        if isinstance(val, dict):
                            val = val.get("quantity", val.get("value"))
                        amount = balance_number(val)
                        if isinstance(cur, str) and amount is not None and amount != 0 and len(balances) < 20:
                            balances[scrub(cur[:20], secrets)] = balance_text(val)
            if balances:
                item["nonzero_balances"] = balances
            summaries.append(item)
    return summaries


def check_account(env_path, clock=time.time, timeout=20):
    """Consulta de solo lectura GET /derivatives/api/v3/accounts. Nunca envía ni cancela órdenes."""
    out = {"ok": False, "base_url": None}
    secrets = []
    try:
        env = read_env_file(env_path)
        key, secret = env.get("KRAKEN_FUTURES_API_KEY"), env.get("KRAKEN_FUTURES_API_SECRET")
        secrets = [v for v in (key, secret, env.get("BINANCE_PROXY_URL")) if v]
        credentials(env)
        base = base_url(env)
        out["base_url"] = base
        proxies = proxy_map(env)
    except Blocked as e:
        out["error"] = scrub(e.reason, secrets)
        return out
    nonce = next_nonce(clock)
    signature = authent("", nonce, ACCOUNTS, secret)
    headers = {"APIKey": key, "Nonce": nonce, "Authent": signature, "Accept": "application/json",
               "User-Agent": USER_AGENT}
    status, result, _ = http_request("GET", base + ACCOUNTS, headers, None, proxies, timeout)
    if (status is None or not 200 <= status < 300 or not isinstance(result, dict)
            or result.get("result") != "success" or not isinstance(result.get("accounts"), dict)):
        detail = result.get("error") if isinstance(result, dict) and isinstance(result.get("error"), str) else ""
        low = detail.lower()
        if "authentication" in low or status in (401, 403):
            es = "Kraken Futures rechazó la autenticación: revisa KRAKEN_FUTURES_API_KEY y KRAKEN_FUTURES_API_SECRET, y que correspondan a este servidor (Demo o real)."
            en = "Kraken Futures rejected the authentication: check KRAKEN_FUTURES_API_KEY and KRAKEN_FUTURES_API_SECRET, and that they belong to this server (Demo or live)."
        elif "nonce" in low:
            es, en = "Kraken Futures rechazó el nonce; revisa la hora del computador.", \
                     "Kraken Futures rejected the nonce; check the computer clock."
        elif status is None:
            es, en = "No se pudo conectar con Kraken Futures; revisa KRAKEN_FUTURES_BASE_URL y la conexión.", \
                     "Could not connect to Kraken Futures; check KRAKEN_FUTURES_BASE_URL and the connection."
        else:
            es, en = "Kraken Futures no completó la consulta de la cuenta.", \
                     "Kraken Futures did not complete the account query."
        if status is not None:
            es += f" (HTTP {status})"
            en += f" (HTTP {status})"
            out["http_status"] = status
        if detail:
            es += ": " + scrub(detail, secrets)
            en += ": " + scrub(detail, secrets)
        out["error"], out["error_en"] = es, en
        return out
    out.update({"ok": True, "accounts": _accounts_summary(result, secrets),
                "demo": "demo-futures" in base})
    return scrub_result(out, secrets, [signature])
