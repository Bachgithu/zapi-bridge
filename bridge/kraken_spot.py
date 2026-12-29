"""Adaptador Kraken Spot (kraken_spot) con firma local HMAC-SHA512 (API-Sign) y límites de riesgo."""
import base64
import hashlib
import hmac
import re
import time
from decimal import localcontext
from urllib.parse import urlencode

from .exchanges import (USER_AGENT, OrderStore, balance_number, balance_text, check_base_url, check_bool,
                        check_cap, check_list, client_id, decimal_text, decode_b64_secret, http_request,
                        next_nonce, number, parse_record, proxy_map, read_env_file, scrub, scrub_result,
                        valid_credential)
from .security import Blocked, deny, require_live
from .testnet import guard_env
from .transport import TransportError

KIND = "kraken_spot"
DEFAULT_BASE_URL = "https://api.kraken.com"
ALLOWED_HOSTS = {"api.kraken.com"}
CONFIG_KEYS = {"adapter", "allowed_pairs", "allowed_sides", "allowed_order_types", "max_notional_usd", "test_mode", "credential_prefix"}
ORDER_FIELDS = {"pair", "type", "ordertype", "volume", "price", "notional_usd", "cost", "oflags",
                "entry_price", "stop_loss", "risk_pct", "equity_pct", "close_pct"}
ENDPOINTS = {"/0/private/AddOrder", "/0/private/CancelOrder", "/0/private/QueryOrders"}
PAIR_RE = re.compile(r"[A-Z0-9]{2,20}(?:/[A-Z0-9]{2,20})?")
TXID_RE = re.compile(r"[A-Z0-9-]{5,40}")
LABEL = "Kraken Spot"


def client_order_id(service, revision):
    return client_id("zapik_", service, revision)


def validate_config_options(c):
    if not isinstance(c, dict):
        deny("blocked_allowlist", "Configuración de Kraken Spot no válida.")
    unknown = set(c) - CONFIG_KEYS
    if unknown:
        deny("blocked_allowlist", "Campos de Kraken Spot no permitidos: " + ", ".join(sorted(map(str, unknown))))
    pairs = c.get("allowed_pairs")
    if not isinstance(pairs, list) or not pairs or len(pairs) > 50:
        deny("blocked_risk", "Kraken Spot requiere una lista allowed_pairs no vacía.")
    for p in pairs:
        if not isinstance(p, str) or not PAIR_RE.fullmatch(p.upper()):
            deny("blocked_risk", "Par de Kraken Spot no válido.")
    if len({p.upper() for p in pairs}) != len(pairs):
        deny("blocked_risk", "allowed_pairs contiene duplicados.")
    check_list(c, "allowed_sides", ["buy", "sell"], ("buy", "sell"), LABEL, lower=True)
    check_list(c, "allowed_order_types", ["market", "limit"], ("market", "limit"), LABEL, lower=True)
    check_cap(c, "max_notional_usd", 15.0)
    check_bool(c, "test_mode", True)
    from .exchanges import check_credential_prefix
    check_credential_prefix(c)
    return c


def sanitize_order(raw):
    obj = parse_record(raw, LABEL)
    if set(obj) - ORDER_FIELDS:
        deny("blocked_risk", "La orden de Kraken Spot contiene campos no permitidos.")
    return obj


def base_url(env):
    return check_base_url(env.get("KRAKEN_BASE_URL") or DEFAULT_BASE_URL, "KRAKEN_BASE_URL", ALLOWED_HOSTS)


def credentials(env, prefix=None):
    k_name = f"{prefix}_KRAKEN_API_KEY" if prefix else "KRAKEN_API_KEY"
    s_name = f"{prefix}_KRAKEN_API_SECRET" if prefix else "KRAKEN_API_SECRET"
    key, secret = env.get(k_name), env.get(s_name)
    if not valid_credential(key):
        deny("blocked_credentials", f"Falta {k_name} válido en el archivo local .env.")
    decode_b64_secret(secret, s_name)
    return key, secret


def sign(uri_path, postdata, nonce, secret):
    encoded = (nonce + postdata).encode("utf-8")
    message = uri_path.encode("utf-8") + hashlib.sha256(encoded).digest()
    return base64.b64encode(hmac.new(base64.b64decode(secret), message, hashlib.sha512).digest()).decode("ascii")


def _oflags(value):
    if value is None:
        return []
    if not isinstance(value, str):
        deny("blocked_risk", "oflags no válido.")
    flags = [f.strip().lower() for f in value.split(",") if f.strip()]
    if any(f not in ("viqc", "post") for f in flags) or len(set(flags)) != len(flags):
        deny("blocked_risk", "oflags solo admite viqc y post.")
    return flags


def validate_order(c, order, service, revision):
    validate_config_options(c)
    if not isinstance(order, dict):
        deny("blocked_risk", "Orden de Kraken Spot no válida.")
    if set(order) - ORDER_FIELDS:
        deny("blocked_risk", "La orden de Kraken Spot contiene campos no permitidos.")
    pair = order.get("pair")
    allowed_pairs = {p.upper() for p in c["allowed_pairs"]}
    if not isinstance(pair, str) or pair.upper() not in allowed_pairs:
        deny("blocked_risk", "Par no permitido por la configuración local de Kraken Spot.")
    side = order.get("type")
    kind = order.get("ordertype")
    sides = check_list(c, "allowed_sides", ["buy", "sell"], ("buy", "sell"), LABEL, lower=True)
    types = check_list(c, "allowed_order_types", ["market", "limit"], ("market", "limit"), LABEL, lower=True)
    if not isinstance(side, str) or side.lower() not in sides:
        deny("blocked_risk", "Lado de la orden no permitido por la configuración local de Kraken Spot.")
    if not isinstance(kind, str) or kind.lower() not in types:
        deny("blocked_risk", "Tipo de orden no permitido por la configuración local de Kraken Spot.")
    side, kind = side.lower(), kind.lower()
    flags = _oflags(order.get("oflags"))
    params = {"pair": pair.upper(), "type": side, "ordertype": kind}
    if kind == "limit":
        if "volume" not in order or "price" not in order or set(order) & {"notional_usd", "cost"}:
            deny("blocked_risk", "No se puede verificar el importe: una orden limit requiere volume y price.")
        if "viqc" in flags:
            deny("blocked_risk", "viqc solo se admite en órdenes market.")
        volume = number(order["volume"], "volume")
        price = number(order["price"], "price")
        with localcontext() as ctx:
            ctx.prec = 100
            notional = volume * price
        params.update({"volume": decimal_text(volume), "price": decimal_text(price)})
    else:
        if "price" in order:
            deny("blocked_risk", "Una orden market no admite price.")
        declared = [number(order[k], k) for k in ("notional_usd", "cost") if k in order]
        if "viqc" in flags:
            if "volume" not in order:
                deny("blocked_risk", "No se puede verificar el importe: viqc requiere volume (importe en cotización).")
            volume = number(order["volume"], "volume")
            notional = max(declared + [volume])
            params["volume"] = decimal_text(volume)
        else:
            if not declared:
                deny("blocked_risk", "No se puede verificar el importe: una orden market requiere notional_usd o cost.")
            notional = max(declared)
            if "volume" in order:
                params["volume"] = decimal_text(number(order["volume"], "volume"))
            else:
                # Sin volumen en la moneda base: se envía el importe en la moneda de cotización.
                params["volume"] = decimal_text(notional)
                flags.append("viqc")
    cap = check_cap(c, "max_notional_usd", 15.0)
    if notional > cap:
        deny("blocked_risk", f"El importe de la orden ({decimal_text(notional)} USD) supera el máximo local de {decimal_text(cap)} USD.")
    if flags:
        params["oflags"] = ",".join(flags)
    return params, notional


class KrakenSpotAdapter:
    kind = KIND

    def __init__(self, cfg, service="servicio_kraken_spot", env_path=None, env=None, live=False,
                 stop_file=None, ledger=None, clock=time.time):
        from .security import validate_config
        self.cfg = validate_config(cfg)
        self.service = service
        if service not in cfg["services"] or cfg.get("service_adapters", {}).get(service, {}).get("adapter") != KIND:
            deny("blocked_allowlist", "Servicio Kraken Spot no habilitado.")
        self.env_path = env_path
        self.env = {} if env is None else env
        self.live = live
        self.stop_file = stop_file
        self.clock = clock
        self.store = OrderStore(ledger, "kraken_spot_orders")
        self.message = None
        self.approval_state = None

    def _config(self):
        return validate_config_options(self.cfg["service_adapters"][self.service])

    def _guard(self):
        require_live(self.env, self.live, self.stop_file)
        if self.approval_state is None:
            deny("blocked_integrity", "Falta verificar la aprobación de la orden de Kraken Spot.")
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

    def _private(self, path, params):
        if path not in ENDPOINTS and path != "/0/private/Balance":
            deny("blocked_allowlist", "Endpoint de Kraken Spot no permitido.")
        from .subaccounts import credential_prefix_for_service
        env = guard_env(self, read_env_file(self.env_path))
        key, secret = credentials(env, prefix=credential_prefix_for_service(self.cfg, self.service))
        nonce = next_nonce(self.clock)
        body = {"nonce": nonce, **params}
        postdata = urlencode(body)
        signature = sign(path, postdata, nonce, secret)
        headers = {"API-Key": key, "API-Sign": signature, "Accept": "application/json",
                   "Content-Type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT}
        status, result, _ = http_request("POST", base_url(env) + path, headers, postdata.encode("ascii"),
                                         proxy_map(env))
        if status is None or not 200 <= status < 300 or not isinstance(result, dict):
            http = f" (HTTP {status})" if status is not None else ""
            raise TransportError(None, "Kraken Spot no completó la operación" + http)
        errors = result.get("error")
        if isinstance(errors, list) and errors:
            text = "; ".join(scrub(e, [key, secret, signature]) for e in errors[:3] if isinstance(e, str))
            raise TransportError(None, "Kraken rechazó la operación: " + (text or "error"))
        if not isinstance(errors, list) or not isinstance(result.get("result"), dict):
            raise TransportError(None, "Kraken Spot devolvió una respuesta no válida.")
        return result["result"]

    def _request(self, path, params):
        self._guard()
        if path not in ENDPOINTS:
            deny("blocked_allowlist", "Endpoint de Kraken Spot no permitido.")
        test = self._config().get("test_mode", True)
        if test and path == "/0/private/AddOrder" and params.get("validate") != "true":
            deny("blocked_risk", "El modo de prueba exige validate=true en Kraken.")
        if test and path != "/0/private/AddOrder":
            deny("blocked_risk", "El modo de prueba no consulta ni cancela órdenes reales.")
        if not test and params.get("validate"):
            deny("blocked_risk", "validate solo se usa en modo de prueba.")
        self._guard()
        return self._private(path, params)

    def _check_ob(self, ob):
        if not isinstance(ob, dict) or ob.get("service") != self.service:
            deny("blocked_integrity", "Operación de Kraken Spot incoherente.")

    def _order(self, ob):
        self._check_ob(ob)
        if ob.get("objective") != "crear" or ob.get("action_applied") != "crear":
            deny("blocked_risk", "Kraken Spot solo crea órdenes con crear; para cancelar usa eliminar o deshacer.")
        params, notional = validate_order(self._config(), sanitize_order(ob.get("record")), self.service,
                                          ob.get("revision"))
        return params, notional, client_order_id(self.service, ob.get("revision"))

    def _cancel_target(self, external_id, ob):
        self._check_ob(ob)
        if ob.get("objective") not in ("eliminar", "deshacer"):
            deny("blocked_risk", "Operación de cancelación de Kraken Spot no válida.")
        stored = self._get(external_id)
        if stored is None:
            deny("blocked_integrity", "No hay una orden local de Kraken Spot que corresponda a esta cancelación.")
        if stored["pair"] not in {p.upper() for p in self._config()["allowed_pairs"]}:
            deny("blocked_risk", "El par de la orden que se desea cancelar ya no está permitido.")
        return stored

    def preflight_order(self, action, external_id, record, ob, state):
        self.approval_state = state
        self.message = None
        self.preflight(action, external_id, record, ob)

    def preflight(self, action, external_id, record, ob):
        self._guard()
        if action == "crear":
            _, _, cid = self._order(ob)
            if self._get(cid) is not None:
                deny("blocked_replay", "Esta orden de Kraken Spot ya fue enviada; no se repite.")
            self._env()
        elif action == "eliminar":
            stored = self._cancel_target(external_id, ob)
            if not stored["test_mode"] and stored["ordertype"] == "limit":
                self._check_cancel_environment(stored)
                self._env()
        else:
            deny("blocked_risk", "Kraken Spot no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def _check_cancel_environment(self, stored):
        if self._config().get("test_mode", True) != stored["test_mode"]:
            deny("blocked_risk", "La orden se creó en otro modo de Kraken Spot; restaura ese modo para cancelarla.")
        if base_url(guard_env(self, read_env_file(self.env_path))) != stored["base_url"]:
            deny("blocked_risk", "La orden pertenece a otro servidor de Kraken; no se cancela.")

    def create(self, record, ob):
        self._guard()
        params, notional, cid = self._order(ob)
        if record != sanitize_order(ob["record"]):
            deny("blocked_integrity", "La orden de Kraken Spot no coincide con HEL.")
        if self._get(cid) is not None:
            deny("blocked_replay", "Esta orden de Kraken Spot ya fue enviada; no se repite.")
        env = self._env()
        test = self._config().get("test_mode", True)
        stored = {"client_order_id": cid, "txid": None, "pair": params["pair"], "type": params["type"],
                  "ordertype": params["ordertype"], "test_mode": test, "base_url": base_url(env),
                  "status": "SENDING", "notional_usd": decimal_text(notional)}
        self._put(stored)
        body = dict(params)
        if test:
            body["validate"] = "true"
        result = self._request("/0/private/AddOrder", body)
        if test:
            stored["status"] = "VALIDATED"
            self.message = "Kraken validó la orden (validate=true); no se colocó ninguna orden."
        else:
            txids = result.get("txid")
            if (not isinstance(txids, list) or len(txids) != 1 or not isinstance(txids[0], str)
                    or not TXID_RE.fullmatch(txids[0])):
                raise TransportError(None, "Kraken devolvió una orden con identificador inesperado.")
            stored["txid"] = txids[0]
            stored["status"] = "PLACED"
            self.message = "Orden Kraken Spot enviada."
        self._put(stored)
        return cid

    def update(self, external_id, record, ob):
        deny("blocked_risk", "Kraken Spot no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def restore(self, external_id, record, ob):
        deny("blocked_risk", "Kraken Spot no vuelve a crear una orden mediante deshacer; crea una orden nueva.")

    def delete(self, external_id, ob):
        self._guard()
        stored = self._cancel_target(external_id, ob)
        if stored["test_mode"]:
            self.message = "Orden de prueba: solo fue validada; no existe una orden abierta que cancelar."
            return external_id
        if stored["ordertype"] == "market":
            self.message = "Orden de mercado: no se cancela ni se revierte automáticamente."
            return external_id
        self._check_cancel_environment(stored)
        txid = stored.get("txid")
        if not isinstance(txid, str) or not TXID_RE.fullmatch(txid):
            deny("blocked_integrity", "No hay un txid local de Kraken para esta orden.")
        query = self._request("/0/private/QueryOrders", {"txid": txid})
        current = query.get(txid)
        if not isinstance(current, dict) or not isinstance(current.get("status"), str):
            raise TransportError(None, "No se pudo verificar si la orden de Kraken sigue abierta.")
        status = current["status"]
        if status == "closed":
            stored["status"] = "FILLED"
            self._put(stored)
            self.message = "La orden ya está completamente ejecutada; no se canceló ni se revirtió."
            return external_id
        if status in ("canceled", "expired"):
            stored["status"] = status.upper()
            self._put(stored)
            self.message = f"La orden ya estaba cerrada ({status}); no se envió una cancelación."
            return external_id
        if status not in ("open", "pending"):
            raise TransportError(None, "No se pudo verificar si la orden de Kraken sigue abierta.")
        result = self._request("/0/private/CancelOrder", {"txid": txid})
        count = result.get("count")
        if type(count) is not int or count < 1:
            raise TransportError(None, "Kraken no confirmó la cancelación.")
        stored["status"] = "CANCELED"
        self._put(stored)
        self.message = "Orden abierta de Kraken Spot cancelada."
        return external_id

    def preview(self, action, external_id, ob):
        c = self._config()
        base = base_url(guard_env(self, read_env_file(self.env_path)))
        test = c.get("test_mode", True)
        if action == "crear":
            params, notional, _ = self._order(ob)
            payload = dict(params)
            if test:
                payload["validate"] = "true"
            return {"adapter": KIND, "url": base + "/0/private/AddOrder", "method": "POST",
                    "auth_type": "kraken_hmac_sha512", "test_mode": test,
                    "notional_usd": decimal_text(notional), "payload": payload}
        if action == "eliminar":
            stored = self._get(external_id)
            if stored is None:
                deny("blocked_integrity", "No hay una orden local de Kraken Spot que corresponda a esta cancelación.")
            self._cancel_target(external_id, ob)
            if stored["test_mode"] or stored["ordertype"] == "market":
                msg = ("Orden de prueba: no existe una orden abierta que cancelar." if stored["test_mode"]
                       else "Orden de mercado: no se cancela ni se revierte automáticamente.")
                return {"adapter": KIND, "url": None, "method": None, "auth_type": "kraken_hmac_sha512",
                        "test_mode": test, "message": msg, "payload": None}
            if test != stored["test_mode"] or base != stored["base_url"]:
                deny("blocked_risk", "La orden pertenece a otro modo o servidor de Kraken.")
            return {"adapter": KIND, "url": base + "/0/private/CancelOrder", "method": "POST",
                    "auth_type": "kraken_hmac_sha512", "test_mode": test, "payload": {"txid": stored.get("txid")},
                    "message": "Antes de cancelar se consultará el estado de la orden."}
        deny("blocked_risk", "Kraken Spot no admite actualizar órdenes; cancela la orden y crea una nueva.")


def _kraken_error(errors, status, secrets):
    text = "; ".join(scrub(e, secrets) for e in (errors or [])[:3] if isinstance(e, str))
    low = text.lower()
    if "invalid key" in low:
        es, en = "Kraken rechazó la clave API: revisa KRAKEN_API_KEY.", "Kraken rejected the API key: check KRAKEN_API_KEY."
    elif "invalid signature" in low:
        es, en = "La firma no es válida: revisa KRAKEN_API_SECRET (debe ser el secreto base64 de Kraken).", \
                 "The signature is invalid: check KRAKEN_API_SECRET (it must be the base64 secret from Kraken)."
    elif "invalid nonce" in low:
        es, en = "Kraken rechazó el nonce; revisa la hora del computador.", "Kraken rejected the nonce; check the computer clock."
    elif "permission denied" in low:
        es, en = ("La clave API de Kraken no tiene permiso para consultar fondos (Query Funds).",
                  "The Kraken API key lacks permission to query funds (Query Funds).")
    elif status is None:
        es, en = "No se pudo conectar con Kraken; revisa KRAKEN_BASE_URL y la conexión.", \
                 "Could not connect to Kraken; check KRAKEN_BASE_URL and the connection."
    else:
        es, en = "Kraken no completó la consulta de saldos.", "Kraken did not complete the balance query."
    if text:
        es += " (" + text + ")"
        en += " (" + text + ")"
    elif status is not None:
        es += f" (HTTP {status})"
        en += f" (HTTP {status})"
    return es, en


def check_account(env_path, clock=time.time, timeout=20):
    """Consulta de solo lectura POST /0/private/Balance. Nunca crea ni cancela órdenes."""
    out = {"ok": False, "base_url": None}
    secrets = []
    try:
        env = read_env_file(env_path)
        key, secret = env.get("KRAKEN_API_KEY"), env.get("KRAKEN_API_SECRET")
        secrets = [v for v in (key, secret, env.get("BINANCE_PROXY_URL")) if v]
        credentials(env)
        base = base_url(env)
        out["base_url"] = base
        proxies = proxy_map(env)
    except Blocked as e:
        out["error"] = scrub(e.reason, secrets)
        return out
    path = "/0/private/Balance"
    nonce = next_nonce(clock)
    postdata = urlencode({"nonce": nonce})
    signature = sign(path, postdata, nonce, secret)
    headers = {"API-Key": key, "API-Sign": signature, "Accept": "application/json",
               "Content-Type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT}
    status, result, _ = http_request("POST", base + path, headers, postdata.encode("ascii"), proxies, timeout)
    errors = result.get("error") if isinstance(result, dict) else None
    balances = result.get("result") if isinstance(result, dict) else None
    if (status is None or not 200 <= status < 300 or not isinstance(result, dict)
            or not isinstance(errors, list) or errors or not isinstance(balances, dict)):
        es, en = _kraken_error(errors if isinstance(errors, list) else None, status, secrets)
        out["error"], out["error_en"] = es, en
        if status is not None:
            out["http_status"] = status
        return out
    nonzero = []
    checked = 0
    for asset, value in balances.items():
        if not isinstance(asset, str):
            continue
        checked += 1
        amount = balance_number(value)
        if amount is not None and amount != 0:
            nonzero.append((abs(amount), {"asset": scrub(asset[:20], secrets), "balance": balance_text(value)}))
    nonzero.sort(key=lambda x: x[0], reverse=True)
    out.update({
        "ok": True,
        "nonzero_balances": [item for _, item in nonzero[:20]],
        "nonzero_total": len(nonzero),
        "total_assets_checked": checked,
    })
    return scrub_result(out, secrets, [signature])
