"""Adaptador Binance USDS-M Futures (binance_futures) con firma local HMAC-SHA256 y límites de riesgo."""
import hashlib
import hmac
import re
import time
from decimal import Decimal, localcontext
from urllib.parse import urlencode

from .exchanges import (USER_AGENT, OrderStore, balance_number, balance_text, check_base_url, check_bool,
                        check_cap, check_leverage_cap, check_list, check_order_leverage, client_id,
                        decimal_text, http_request, number, parse_record, proxy_map, read_env_file,
                        scrub, scrub_result, valid_credential)
from .security import Blocked, deny, require_live
from .testnet import guard_env
from .transport import TransportError

KIND = "binance_futures"
DEFAULT_BASE_URL = "https://testnet.binancefuture.com"
CONFIG_KEYS = {"adapter", "allowed_symbols", "allowed_sides", "allowed_order_types", "max_notional_usdt",
               "max_leverage", "allow_reduce_only", "test_mode", "credential_prefix"}
ORDER_FIELDS = {"symbol", "side", "type", "quantity", "price", "timeInForce", "quoteOrderQty",
                "notional_usdt", "leverage", "reduceOnly", "entry_price", "stop_loss", "risk_pct",
                "equity_pct", "close_pct"}
ENDPOINTS = {
    ("POST", "/fapi/v1/order/test"),
    ("POST", "/fapi/v1/order"),
    ("GET", "/fapi/v1/order"),
    ("DELETE", "/fapi/v1/order"),
    ("POST", "/fapi/v1/leverage"),
}
SYMBOL_RE = re.compile(r"[A-Z0-9]{2,20}")
LABEL = "Binance Futuros"


def client_order_id(service, revision):
    return client_id("zapif_", service, revision)


def validate_config_options(c):
    if not isinstance(c, dict):
        deny("blocked_allowlist", "Configuración de Binance Futuros no válida.")
    unknown = set(c) - CONFIG_KEYS
    if unknown:
        deny("blocked_allowlist", "Campos de Binance Futuros no permitidos: " + ", ".join(sorted(map(str, unknown))))
    symbols = c.get("allowed_symbols")
    if not isinstance(symbols, list) or not symbols or len(symbols) > 50:
        deny("blocked_risk", "Binance Futuros requiere una lista allowed_symbols no vacía.")
    for s in symbols:
        if not isinstance(s, str) or not SYMBOL_RE.fullmatch(s):
            deny("blocked_risk", "Símbolo de Binance Futuros no válido.")
        if not s.endswith("USDT") or len(s) <= 4:
            deny("blocked_risk", "Solo se permiten contratos USDS-M cotizados en USDT para verificar el importe.")
    if len(set(symbols)) != len(symbols):
        deny("blocked_risk", "allowed_symbols contiene duplicados.")
    check_list(c, "allowed_sides", ["BUY", "SELL"], ("BUY", "SELL"), LABEL)
    check_list(c, "allowed_order_types", ["MARKET", "LIMIT"], ("MARKET", "LIMIT"), LABEL)
    check_cap(c, "max_notional_usdt", 15.0)
    check_leverage_cap(c)
    check_bool(c, "allow_reduce_only", True)
    check_bool(c, "test_mode", True)
    from .exchanges import check_credential_prefix
    check_credential_prefix(c)
    return c


def sanitize_order(raw):
    obj = parse_record(raw, LABEL)
    if set(obj) - ORDER_FIELDS:
        deny("blocked_risk", "La orden de Binance Futuros contiene campos no permitidos.")
    return obj


def base_url(env):
    return check_base_url(env.get("BINANCE_FUTURES_BASE_URL") or DEFAULT_BASE_URL, "BINANCE_FUTURES_BASE_URL")


def credentials(env, prefix=None):
    if prefix:
        key = env.get(f"{prefix}_BINANCE_FUTURES_API_KEY") or env.get(f"{prefix}_BINANCE_API_KEY")
        secret = env.get(f"{prefix}_BINANCE_FUTURES_API_SECRET") or env.get(f"{prefix}_BINANCE_API_SECRET")
        if not valid_credential(key) or not valid_credential(secret):
            deny("blocked_credentials", f"Faltan {prefix}_BINANCE_FUTURES_API_KEY / {prefix}_BINANCE_API_KEY válidos en .env.")
        return key, secret
    key = env.get("BINANCE_FUTURES_API_KEY") or env.get("BINANCE_API_KEY")
    secret = env.get("BINANCE_FUTURES_API_SECRET") or env.get("BINANCE_API_SECRET")
    if not valid_credential(key) or not valid_credential(secret):
        deny("blocked_credentials", "Faltan BINANCE_API_KEY o BINANCE_API_SECRET válidos en el archivo local .env "
                                    "(o BINANCE_FUTURES_API_KEY / BINANCE_FUTURES_API_SECRET).")
    return key, secret


def sign(secret, query):
    return hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()


def validate_order(c, order, service, revision):
    """Valida la orden contra los límites locales. Devuelve (params, info).

    info["needs_mark"] indica que el importe MARKET solo puede verificarse con el precio de marca.
    """
    validate_config_options(c)
    if not isinstance(order, dict):
        deny("blocked_risk", "Orden de Binance Futuros no válida.")
    if set(order) - ORDER_FIELDS:
        deny("blocked_risk", "La orden de Binance Futuros contiene campos no permitidos.")
    symbol, side, kind = order.get("symbol"), order.get("side"), order.get("type")
    if not isinstance(symbol, str) or symbol not in c["allowed_symbols"]:
        deny("blocked_risk", "Símbolo no permitido por la configuración local de Binance Futuros.")
    sides = check_list(c, "allowed_sides", ["BUY", "SELL"], ("BUY", "SELL"), LABEL)
    types = check_list(c, "allowed_order_types", ["MARKET", "LIMIT"], ("MARKET", "LIMIT"), LABEL)
    if not isinstance(side, str) or side not in sides:
        deny("blocked_risk", "Lado de la orden no permitido por la configuración local de Binance Futuros.")
    if not isinstance(kind, str) or kind not in types:
        deny("blocked_risk", "Tipo de orden no permitido por la configuración local de Binance Futuros.")
    leverage = check_order_leverage(order, check_leverage_cap(c))
    reduce_only = order.get("reduceOnly", False)
    if type(reduce_only) is not bool:
        deny("blocked_risk", "reduceOnly debe ser verdadero o falso.")
    if reduce_only and not c.get("allow_reduce_only", True):
        deny("blocked_risk", "reduceOnly no está permitido por la configuración local.")

    params = {"symbol": symbol, "side": side, "type": kind}
    info = {"needs_mark": False, "quantity": None, "declared": None, "leverage": leverage}
    if kind == "LIMIT":
        required = {"symbol", "side", "type", "quantity", "price"}
        if not required <= set(order) or set(order) & {"quoteOrderQty", "notional_usdt"}:
            deny("blocked_risk", "No se puede verificar el importe: una orden LIMIT requiere quantity y price.")
        qty = number(order["quantity"], "quantity")
        price = number(order["price"], "price")
        tif = order.get("timeInForce", "GTC")
        if tif not in ("GTC", "IOC", "FOK", "GTX"):
            deny("blocked_risk", "timeInForce no válido; usa GTC, IOC, FOK o GTX.")
        with localcontext() as ctx:
            ctx.prec = 100
            notional = qty * price
        params.update({"quantity": decimal_text(qty), "price": decimal_text(price), "timeInForce": tif})
    elif kind == "MARKET":
        if "price" in order or "timeInForce" in order:
            deny("blocked_risk", "Una orden MARKET no admite price ni timeInForce.")
        if "quantity" not in order:
            deny("blocked_risk", "Una orden MARKET de Binance Futuros requiere quantity (contratos).")
        qty = number(order["quantity"], "quantity")
        params["quantity"] = decimal_text(qty)
        info["quantity"] = qty
        declared = [number(order[k], k) for k in ("notional_usdt", "quoteOrderQty") if k in order]
        if declared:
            notional = max(declared)
            info["declared"] = notional
        else:
            notional = None
            info["needs_mark"] = True
    else:
        deny("blocked_risk", "Tipo de orden no admitido.")
    if reduce_only:
        params["reduceOnly"] = "true"
    cap = check_cap(c, "max_notional_usdt", 15.0)
    if notional is not None and notional > cap:
        deny("blocked_risk", f"El importe de la orden ({decimal_text(notional)} USDT) supera el máximo local de {decimal_text(cap)} USDT.")
    params["newClientOrderId"] = client_order_id(service, revision)
    info["notional"] = notional
    info["cap"] = cap
    return params, info


class BinanceFuturesAdapter:
    kind = KIND

    def __init__(self, cfg, service="servicio_binance_futures", env_path=None, env=None, live=False,
                 stop_file=None, ledger=None, clock=time.time):
        from .security import validate_config
        self.cfg = validate_config(cfg)
        self.service = service
        if service not in cfg["services"] or cfg.get("service_adapters", {}).get(service, {}).get("adapter") != KIND:
            deny("blocked_allowlist", "Servicio Binance Futuros no habilitado.")
        self.env_path = env_path
        self.env = {} if env is None else env
        self.live = live
        self.stop_file = stop_file
        self.clock = clock
        self.store = OrderStore(ledger, "binance_futures_orders")
        self.message = None
        self.approval_state = None

    def _config(self):
        return validate_config_options(self.cfg["service_adapters"][self.service])

    def _guard(self):
        require_live(self.env, self.live, self.stop_file)
        if self.approval_state is None:
            deny("blocked_integrity", "Falta verificar la aprobación de la orden de Binance Futuros.")
        from .policy import check_policy
        check_policy(self.cfg, self.service, self.approval_state)

    def _get(self, cid):
        return self.store.get(cid, self.service)

    def _put(self, data):
        self.store.put(data, self.service)

    def check_account(self):
        return check_account(self.env_path, clock=self.clock)

    def _prefix(self):
        from .subaccounts import credential_prefix_for_service
        return credential_prefix_for_service(self.cfg, self.service)

    def _env(self):
        env = guard_env(self, read_env_file(self.env_path))
        credentials(env, prefix=self._prefix())
        base_url(env)
        return env

    def _signed(self, method, path, params, allowed=True):
        env = guard_env(self, read_env_file(self.env_path))
        key, secret = credentials(env, prefix=self._prefix())
        base = base_url(env)
        signed = dict(params)
        signed["recvWindow"] = 5000
        signed["timestamp"] = int(self.clock() * 1000)
        query = urlencode(signed)
        query += "&signature=" + sign(secret, query)
        headers = {"X-MBX-APIKEY": key, "Accept": "application/json", "User-Agent": USER_AGENT}
        url = base + path
        data = None
        if method == "POST":
            data = query.encode("ascii")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            url += "?" + query
        status, result, _ = http_request(method, url, headers, data, proxy_map(env))
        code = result.get("code") if isinstance(result, dict) and type(result.get("code")) is int else None
        if status is None or not 200 <= status < 300 or not isinstance(result, dict) or (code is not None and code < 0):
            suffix = f"; código Binance {code}" if code is not None else ""
            http = f" (HTTP {status})" if status is not None else ""
            raise TransportError(None, "Binance Futuros no completó la operación" + suffix + http)
        return result

    def _request(self, method, path, params):
        self._guard()
        if (method, path) not in ENDPOINTS:
            deny("blocked_allowlist", "Endpoint de Binance Futuros no permitido.")
        test = self._config().get("test_mode", True)
        if method == "POST" and path in ("/fapi/v1/order", "/fapi/v1/order/test") \
                and path != ("/fapi/v1/order/test" if test else "/fapi/v1/order"):
            deny("blocked_risk", "El endpoint no corresponde al modo de Binance Futuros configurado.")
        if test and (method in ("GET", "DELETE") or path == "/fapi/v1/leverage"):
            deny("blocked_risk", "El modo de prueba no consulta, cancela ni cambia apalancamiento de órdenes reales.")
        self._guard()
        return self._signed(method, path, params)

    def _mark_price(self, symbol):
        env = guard_env(self, read_env_file(self.env_path))
        url = base_url(env) + "/fapi/v1/premiumIndex?" + urlencode({"symbol": symbol})
        status, result, _ = http_request("GET", url, {"Accept": "application/json", "User-Agent": USER_AGENT},
                                         None, proxy_map(env))
        if status is None or not 200 <= status < 300 or not isinstance(result, dict) \
                or result.get("symbol") != symbol:
            deny("blocked_risk", "No se puede verificar el importe: Binance Futuros no devolvió el precio de marca.")
        try:
            return number(result.get("markPrice"), "markPrice")
        except Blocked:
            deny("blocked_risk", "No se puede verificar el importe: precio de marca no válido.")

    def _resolve_notional(self, params, info, fetch_mark):
        if not info["needs_mark"] and info["quantity"] is None:
            return info["notional"]
        if info["quantity"] is None:
            return info["notional"]
        if not fetch_mark:
            return info["notional"]
        mark = self._mark_price(params["symbol"])
        with localcontext() as ctx:
            ctx.prec = 100
            computed = info["quantity"] * mark
        notional = computed if info["declared"] is None else max(computed, info["declared"])
        if notional > info["cap"]:
            deny("blocked_risk", f"El importe de la orden ({decimal_text(notional)} USDT al precio de marca) "
                                 f"supera el máximo local de {decimal_text(info['cap'])} USDT.")
        return notional

    def _check_ob(self, ob):
        if not isinstance(ob, dict) or ob.get("service") != self.service:
            deny("blocked_integrity", "Operación de Binance Futuros incoherente.")

    def _order(self, ob):
        self._check_ob(ob)
        if ob.get("objective") != "crear" or ob.get("action_applied") != "crear":
            deny("blocked_risk", "Binance Futuros solo crea órdenes con crear; para cancelar usa eliminar o deshacer.")
        return validate_order(self._config(), sanitize_order(ob.get("record")), self.service, ob.get("revision"))

    def _cancel_target(self, external_id, ob):
        self._check_ob(ob)
        if ob.get("objective") not in ("eliminar", "deshacer"):
            deny("blocked_risk", "Operación de cancelación de Binance Futuros no válida.")
        stored = self._get(external_id)
        if stored is None:
            deny("blocked_integrity", "No hay una orden local de Binance Futuros que corresponda a esta cancelación.")
        if stored["symbol"] not in self._config()["allowed_symbols"]:
            deny("blocked_risk", "El símbolo de la orden que se desea cancelar ya no está permitido.")
        return stored

    def preflight_order(self, action, external_id, record, ob, state):
        self.approval_state = state
        self.message = None
        self.preflight(action, external_id, record, ob)

    def preflight(self, action, external_id, record, ob):
        self._guard()
        if action == "crear":
            params, info = self._order(ob)
            if self._get(params["newClientOrderId"]) is not None:
                deny("blocked_replay", "Esta orden de Binance Futuros ya fue enviada; no se repite.")
            self._env()
            self._resolve_notional(params, info, fetch_mark=True)
        elif action == "eliminar":
            stored = self._cancel_target(external_id, ob)
            if not stored["test_mode"] and stored["type"] == "LIMIT":
                self._check_cancel_environment(stored)
                self._env()
        else:
            deny("blocked_risk", "Binance Futuros no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def _check_cancel_environment(self, stored):
        if self._config().get("test_mode", True) != stored["test_mode"]:
            deny("blocked_risk", "La orden se creó en otro modo de Binance Futuros; restaura ese modo para cancelarla.")
        if base_url(guard_env(self, read_env_file(self.env_path))) != stored["base_url"]:
            deny("blocked_risk", "La orden pertenece a otro servidor de Binance Futuros; no se cancela.")

    def create(self, record, ob):
        self._guard()
        params, info = self._order(ob)
        if record != sanitize_order(ob["record"]):
            deny("blocked_integrity", "La orden de Binance Futuros no coincide con HEL.")
        cid = params["newClientOrderId"]
        if self._get(cid) is not None:
            deny("blocked_replay", "Esta orden de Binance Futuros ya fue enviada; no se repite.")
        env = self._env()
        notional = self._resolve_notional(params, info, fetch_mark=True)
        c = self._config()
        test = c.get("test_mode", True)
        if info["leverage"] is not None and not test:
            result = self._request("POST", "/fapi/v1/leverage",
                                   {"symbol": params["symbol"], "leverage": info["leverage"]})
            if result.get("symbol") != params["symbol"] or result.get("leverage") != info["leverage"]:
                raise TransportError(None, "Binance Futuros no confirmó el apalancamiento solicitado.")
        stored = {
            "client_order_id": cid, "order_id": None, "symbol": params["symbol"], "side": params["side"],
            "type": params["type"], "test_mode": test, "base_url": base_url(env), "status": "SENDING",
            "notional_usdt": None if notional is None else decimal_text(notional),
        }
        self._put(stored)
        result = self._request("POST", "/fapi/v1/order/test" if test else "/fapi/v1/order", params)
        if test:
            stored["status"] = "TESTED"
            self.message = "Binance Futuros validó la orden de prueba (/fapi/v1/order/test); no se colocó ninguna orden."
        else:
            oid = result.get("orderId")
            if (type(oid) is not int or oid < 0 or result.get("symbol") != params["symbol"]
                    or result.get("clientOrderId") != cid):
                raise TransportError(None, "Binance Futuros devolvió una orden con identificadores inesperados.")
            stored["order_id"] = oid
            status = result.get("status")
            stored["status"] = status if isinstance(status, str) else "UNKNOWN"
            self.message = f"Orden Binance Futuros enviada; estado: {stored['status']}."
        self._put(stored)
        return cid

    def update(self, external_id, record, ob):
        deny("blocked_risk", "Binance Futuros no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def restore(self, external_id, record, ob):
        deny("blocked_risk", "Binance Futuros no vuelve a crear una orden mediante deshacer; crea una orden nueva.")

    def delete(self, external_id, ob):
        self._guard()
        stored = self._cancel_target(external_id, ob)
        if stored["test_mode"]:
            self.message = "Orden de prueba: solo fue validada; no existe una orden abierta que cancelar."
            return external_id
        if stored["type"] == "MARKET":
            self.message = ("Orden de mercado: no se cancela ni se revierte automáticamente. "
                            "Para cerrar la posición se requiere una nueva orden.")
            return external_id
        self._check_cancel_environment(stored)
        ident = {"symbol": stored["symbol"]}
        if stored.get("order_id") is not None:
            ident["orderId"] = stored["order_id"]
        else:
            ident["origClientOrderId"] = stored["client_order_id"]
        current = self._request("GET", "/fapi/v1/order", ident)
        if (current.get("symbol") != stored["symbol"]
                or (stored.get("order_id") is not None and current.get("orderId") != stored["order_id"])):
            raise TransportError(None, "Binance Futuros devolvió una orden diferente al consultar su estado.")
        status = current.get("status")
        if status == "FILLED":
            stored["status"] = "FILLED"
            self._put(stored)
            self.message = "La orden ya está completamente ejecutada; no se canceló ni se revirtió."
            return external_id
        if status in ("CANCELED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"):
            stored["status"] = status
            self._put(stored)
            self.message = f"La orden ya estaba cerrada ({status}); no se envió una cancelación."
            return external_id
        if status not in ("NEW", "PARTIALLY_FILLED"):
            raise TransportError(None, "No se pudo verificar si la orden de Binance Futuros sigue abierta.")
        result = self._request("DELETE", "/fapi/v1/order", ident)
        if result.get("status") != "CANCELED" or result.get("symbol") != stored["symbol"]:
            raise TransportError(None, "Binance Futuros no confirmó la cancelación.")
        stored["status"] = "CANCELED"
        self._put(stored)
        self.message = ("Se canceló la parte pendiente de la orden parcialmente ejecutada; la parte ejecutada no se revierte."
                        if status == "PARTIALLY_FILLED" else "Orden abierta de Binance Futuros cancelada.")
        return external_id

    def preview(self, action, external_id, ob):
        c = self._config()
        env = guard_env(self, read_env_file(self.env_path))
        base = base_url(env)
        test = c.get("test_mode", True)
        if action == "crear":
            params, info = self._order(ob)
            notional = info["notional"]
            path = "/fapi/v1/order/test" if test else "/fapi/v1/order"
            out = {"adapter": KIND, "url": base + path, "method": "POST", "auth_type": "hmac_sha256",
                   "test_mode": test, "notional_usdt": None if notional is None else decimal_text(notional),
                   "payload": params}
            if info["needs_mark"]:
                out["message"] = "El importe se verificará con el precio de marca antes de enviar la orden."
            if info["leverage"] is not None:
                out["leverage"] = info["leverage"]
            return out
        if action == "eliminar":
            stored = self._get(external_id)
            if stored is None:
                deny("blocked_integrity", "No hay una orden local de Binance Futuros que corresponda a esta cancelación.")
            self._cancel_target(external_id, ob)
            if stored["test_mode"] or stored["type"] == "MARKET":
                msg = ("Orden de prueba: no existe una orden abierta que cancelar." if stored["test_mode"]
                       else "Orden de mercado: no se cancela ni se revierte automáticamente.")
                return {"adapter": KIND, "url": None, "method": None, "auth_type": "hmac_sha256",
                        "test_mode": test, "message": msg, "payload": None}
            if test != stored["test_mode"] or base != stored["base_url"]:
                deny("blocked_risk", "La orden pertenece a otro modo o servidor de Binance Futuros.")
            payload = {"symbol": stored["symbol"]}
            if stored.get("order_id") is not None:
                payload["orderId"] = stored["order_id"]
            else:
                payload["origClientOrderId"] = stored["client_order_id"]
            return {"adapter": KIND, "url": base + "/fapi/v1/order", "method": "DELETE",
                    "auth_type": "hmac_sha256", "test_mode": test, "payload": payload,
                    "message": "Antes de cancelar se consultará el estado de la orden."}
        deny("blocked_risk", "Binance Futuros no admite actualizar órdenes; cancela la orden y crea una nueva.")


ACCOUNT_PATH = "/fapi/v2/account"


def _account_error(status, code, msg, secrets):
    parts = []
    if status is not None:
        parts.append(f"HTTP {status}")
    if code is not None:
        parts.append(f"código Binance {code}")
    detail = "; ".join(parts)
    if code == -2014:
        es = "La clave API de Binance no tiene un formato válido."
        en = "The Binance API key format is invalid."
    elif code == -2015:
        es = ("Binance rechazó la clave API: revisa que la clave sea correcta, que la IP esté permitida "
              "y que la clave tenga permiso de lectura y de Futuros.")
        en = ("Binance rejected the API key: check that the key is correct, the IP is allowed, "
              "and the key has read and Futures permission.")
    elif code == -1022:
        es = "La firma no es válida: revisa BINANCE_API_SECRET (o BINANCE_FUTURES_API_SECRET)."
        en = "The signature is invalid: check BINANCE_API_SECRET (or BINANCE_FUTURES_API_SECRET)."
    elif code == -1021:
        es = "La hora del computador está desfasada respecto a Binance; sincroniza el reloj."
        en = "The computer clock is out of sync with Binance; synchronize the clock."
    elif code == -1003 or status in (418, 429):
        es = "Binance limitó temporalmente las solicitudes; espera unos minutos."
        en = "Binance temporarily rate-limited the requests; wait a few minutes."
    elif status in (401, 403, 404):
        es = ("Binance Futuros no autorizó la consulta: revisa la clave, sus permisos de Futuros, "
              "la restricción de IP y que BINANCE_FUTURES_BASE_URL corresponda a esa clave (Testnet o real).")
        en = ("Binance Futures did not authorize the request: check the key, its Futures permission, "
              "the IP restriction, and that BINANCE_FUTURES_BASE_URL matches that key (Testnet or live).")
    elif status is None:
        es = "No se pudo conectar con Binance Futuros; revisa BINANCE_FUTURES_BASE_URL, el proxy y la conexión."
        en = "Could not connect to Binance Futures; check BINANCE_FUTURES_BASE_URL, the proxy, and the connection."
    else:
        es = "Binance Futuros no completó la consulta de la cuenta."
        en = "Binance Futures did not complete the account query."
    if detail:
        es += f" ({detail})"
        en += f" ({detail})"
    if isinstance(msg, str) and msg.strip():
        es += ": " + scrub(msg.strip(), secrets)
        en += ": " + scrub(msg.strip(), secrets)
    return es, en


def check_account(env_path, clock=time.time, timeout=20):
    """Consulta de solo lectura GET /fapi/v2/account. Nunca crea, modifica ni cancela órdenes."""
    out = {"ok": False, "base_url": None}
    secrets = []
    try:
        env = read_env_file(env_path)
        key = env.get("BINANCE_FUTURES_API_KEY") or env.get("BINANCE_API_KEY")
        secret = env.get("BINANCE_FUTURES_API_SECRET") or env.get("BINANCE_API_SECRET")
        secrets = [v for v in (key, secret, env.get("BINANCE_API_KEY"), env.get("BINANCE_API_SECRET"),
                               env.get("BINANCE_PROXY_URL")) if v]
        if env.get("BINANCE_PROXY_URL"):
            from urllib.parse import unquote, urlsplit
            try:
                pw = urlsplit(env["BINANCE_PROXY_URL"]).password
                if pw:
                    secrets.extend([pw, unquote(pw)])
            except ValueError:
                pass
        key, secret = credentials(env)
        base = base_url(env)
        out["base_url"] = base
        proxies = proxy_map(env)
    except Blocked as e:
        out["error"] = scrub(e.reason, secrets)
        return out

    signed = {"recvWindow": 5000, "timestamp": int(clock() * 1000)}
    query = urlencode(signed)
    signature = sign(secret, query)
    url = base + ACCOUNT_PATH + "?" + query + "&signature=" + signature
    headers = {"X-MBX-APIKEY": key, "Accept": "application/json", "User-Agent": USER_AGENT}
    status, result, _ = http_request("GET", url, headers, None, proxies, timeout)
    code = result.get("code") if isinstance(result, dict) and type(result.get("code")) is int else None
    msg = result.get("msg") if isinstance(result, dict) else None
    if status is None or not 200 <= status < 300 or not isinstance(result, dict) or (code is not None and code < 0):
        es, en = _account_error(status, code if code is not None and code < 0 else None, msg, secrets)
        out["error"], out["error_en"] = es, en
        if status is not None:
            out["http_status"] = status
        if code is not None and code < 0:
            out["binance_code"] = code
        return out
    assets = result.get("assets")
    positions = result.get("positions")
    if not isinstance(assets, list):
        out["error"] = "Binance Futuros devolvió una respuesta de cuenta no válida."
        out["error_en"] = "Binance Futures returned an invalid account response."
        return out
    nonzero = []
    checked = 0
    for a in assets:
        if not isinstance(a, dict) or not isinstance(a.get("asset"), str):
            continue
        checked += 1
        wallet = balance_number(a.get("walletBalance"))
        if wallet is not None and wallet != 0:
            nonzero.append((abs(wallet), {
                "asset": scrub(a["asset"][:20], secrets),
                "wallet_balance": balance_text(a.get("walletBalance")),
                "available_balance": balance_text(a.get("availableBalance")),
                "unrealized_profit": balance_text(a.get("unrealizedProfit")),
            }))
    nonzero.sort(key=lambda x: x[0], reverse=True)
    open_positions = 0
    if isinstance(positions, list):
        for p in positions:
            if isinstance(p, dict):
                amt = balance_number(p.get("positionAmt"))
                if amt is not None and amt != 0:
                    open_positions += 1
    out.update({
        "ok": True,
        "can_trade": result.get("canTrade") is True,
        "total_wallet_balance": balance_text(result.get("totalWalletBalance")),
        "available_balance": balance_text(result.get("availableBalance")),
        "total_unrealized_profit": balance_text(result.get("totalUnrealizedProfit")),
        "nonzero_assets": [item for _, item in nonzero[:20]],
        "nonzero_total": len(nonzero),
        "total_assets_checked": checked,
        "open_positions_count": open_positions,
    })
    return scrub_result(out, secrets, [signature])
