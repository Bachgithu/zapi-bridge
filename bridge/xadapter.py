"""Classic single-order adapters for Bybit, KuCoin and Coinbase. Orders go through the venue clients."""
import time

from . import xapi as X
from .exchanges import (OrderStore, check_bool, check_cap, check_credential_prefix, check_leverage_cap, check_list,
                        check_order_leverage, client_id, decimal_text, number, parse_record, read_env_file)
from .security import deny, require_live
from .testnet import enabled as testnet_on, guard_env
from .transport import TransportError

SPOT_KEYS = {"adapter", "allowed_symbols", "allowed_sides", "allowed_order_types", "max_notional_usdt",
             "test_mode", "credential_prefix"}
FUT_KEYS = SPOT_KEYS | {"max_leverage", "allow_reduce_only"}
SPOT_FIELDS = {"symbol", "side", "type", "quantity", "price", "timeInForce", "notional_usdt"}
FUT_FIELDS = SPOT_FIELDS | {"leverage", "reduceOnly"}


def is_fut(kind):
    return kind.endswith("_futures")


def config_keys(kind):
    return FUT_KEYS if is_fut(kind) else SPOT_KEYS


def validate_config_options(c):
    kind = c.get("adapter") if isinstance(c, dict) else None
    if kind not in X.KINDS:
        deny("blocked_allowlist", "Configuración de exchange no válida.")
    name = X.label(kind)
    unknown = set(c) - config_keys(kind)
    if unknown:
        deny("blocked_allowlist", f"Campos de {name} no permitidos: " + ", ".join(sorted(map(str, unknown))))
    syms = c.get("allowed_symbols")
    if not isinstance(syms, list) or not syms or len(syms) > 50:
        deny("blocked_risk", f"{name} requiere una lista allowed_symbols no vacía.")
    for s in syms:
        X.split_symbol(kind, s)
    if len(set(syms)) != len(syms):
        deny("blocked_risk", "allowed_symbols contiene duplicados.")
    check_list(c, "allowed_sides", ["BUY", "SELL"], ("BUY", "SELL"), name)
    check_list(c, "allowed_order_types", ["MARKET", "LIMIT"], ("MARKET", "LIMIT"), name)
    check_cap(c, "max_notional_usdt", 15.0)
    if is_fut(kind):
        check_leverage_cap(c)
        check_bool(c, "allow_reduce_only", True)
    check_bool(c, "test_mode", True)
    check_credential_prefix(c)
    return c


def sanitize_order(kind, raw):
    obj = parse_record(raw, X.label(kind))
    if set(obj) - (FUT_FIELDS if is_fut(kind) else SPOT_FIELDS):
        deny("blocked_risk", f"La orden de {X.label(kind)} contiene campos no permitidos.")
    return obj


def validate_order(c, order, service, revision):
    from .trade_venues import CAPS
    validate_config_options(c)
    kind = c["adapter"]
    name = X.label(kind)
    if not isinstance(order, dict) or set(order) - (FUT_FIELDS if is_fut(kind) else SPOT_FIELDS):
        deny("blocked_risk", f"La orden de {name} contiene campos no permitidos.")
    sym, side, typ = order.get("symbol"), order.get("side"), order.get("type")
    if not isinstance(sym, str) or sym not in c["allowed_symbols"]:
        deny("blocked_risk", f"Símbolo no permitido por la configuración local de {name}.")
    if side not in check_list(c, "allowed_sides", ["BUY", "SELL"], ("BUY", "SELL"), name):
        deny("blocked_risk", f"Lado de la orden no permitido por la configuración local de {name}.")
    if typ not in check_list(c, "allowed_order_types", ["MARKET", "LIMIT"], ("MARKET", "LIMIT"), name):
        deny("blocked_risk", f"Tipo de orden no permitido por la configuración local de {name}.")
    qty = number(order.get("quantity"), "quantity")
    cap = check_cap(c, "max_notional_usdt", 15.0)
    o = {"kind": typ.lower(), "symbol": sym, "side": side, "qty": decimal_text(qty),
         "cid": client_id(X.KINDS[kind][5], service, revision)}
    info = {"qty": qty, "cap": cap, "notional": None, "leverage": None, "price": None}
    if typ == "LIMIT":
        if "notional_usdt" in order:
            deny("blocked_risk", "Una orden LIMIT no admite notional_usdt.")
        px = number(order.get("price"), "price")
        tif = order.get("timeInForce", "GTC")
        if tif not in CAPS[kind]["tif"]:
            deny("blocked_risk", f"timeInForce no válido; usa {', '.join(CAPS[kind]['tif'])}.")
        o.update(price=decimal_text(px), tif=tif)
        info.update(price=px, notional=qty * px)
    else:
        if "price" in order or "timeInForce" in order:
            deny("blocked_risk", "Una orden MARKET no admite price ni timeInForce.")
        if "notional_usdt" in order:
            info["notional"] = number(order["notional_usdt"], "notional_usdt")
    if is_fut(kind):
        info["leverage"] = check_order_leverage(order, check_leverage_cap(c))
        ro = order.get("reduceOnly", False)
        if type(ro) is not bool:
            deny("blocked_risk", "reduceOnly debe ser verdadero o falso.")
        if ro and not c.get("allow_reduce_only", True):
            deny("blocked_risk", "reduceOnly no está permitido por la configuración local.")
        if ro:
            o["reduce_only"] = True
    if info["notional"] is not None and info["notional"] > cap:
        deny("blocked_risk", f"El importe de la orden ({decimal_text(info['notional'])}) supera el máximo local de {decimal_text(cap)}.")
    return o, info


class XAdapter:
    kind = ""

    def __init__(self, cfg, service=None, env_path=None, env=None, live=False, stop_file=None, ledger=None,
                 clock=time.time):
        from .security import validate_config
        service = service or "servicio_" + self.kind
        self.name = X.label(self.kind)
        from .exchanges import require_enabled
        require_enabled(self.kind)
        self.cfg = validate_config(cfg)
        self.service = service
        if service not in cfg["services"] or cfg.get("service_adapters", {}).get(service, {}).get("adapter") != self.kind:
            deny("blocked_allowlist", f"Servicio {self.name} no habilitado.")
        self.env_path, self.env, self.live = env_path, {} if env is None else env, live
        self.stop_file, self.clock = stop_file, clock
        self.store = OrderStore(ledger, self.kind + "_orders")
        self.message = self.approval_state = None
        self.http = None

    def _config(self):
        return validate_config_options(self.cfg["service_adapters"][self.service])

    def _prefix(self):
        from .subaccounts import credential_prefix_for_service
        return credential_prefix_for_service(self.cfg, self.service)

    def _base(self):
        return X.base_url(self.kind, guard_env(self, read_env_file(self.env_path)), testnet_on(self.cfg))

    def _venue(self):
        from .trade_venues import VENUES
        v = VENUES[self.kind](self)
        v._creds(v._env())
        return v

    def _guard(self):
        require_live(self.env, self.live, self.stop_file)
        if self.approval_state is None:
            deny("blocked_integrity", f"Falta verificar la aprobación de la orden de {self.name}.")
        from .policy import check_policy
        check_policy(self.cfg, self.service, self.approval_state)

    def _get(self, cid):
        return self.store.get(cid, self.service)

    def _put(self, data):
        self.store.put(data, self.service)

    def check_account(self):
        from .check_keys import check_account
        return check_account(self.kind, self.env_path, clock=self.clock)

    def _check_ob(self, ob):
        if not isinstance(ob, dict) or ob.get("service") != self.service:
            deny("blocked_integrity", f"Operación de {self.name} incoherente.")

    def _order(self, ob):
        self._check_ob(ob)
        if ob.get("objective") != "crear" or ob.get("action_applied") != "crear":
            deny("blocked_risk", f"{self.name} solo crea órdenes con crear; para cancelar usa eliminar o deshacer.")
        o, info = validate_order(self._config(), sanitize_order(self.kind, ob.get("record")), self.service, ob.get("revision"))
        if self._get(o["cid"]) is not None:
            deny("blocked_replay", f"Esta orden de {self.name} ya fue enviada; no se repite.")
        return o, info

    def _target(self, external_id, ob):
        self._check_ob(ob)
        if ob.get("objective") not in ("eliminar", "deshacer"):
            deny("blocked_risk", f"Operación de cancelación de {self.name} no válida.")
        s = self._get(external_id)
        if s is None:
            deny("blocked_integrity", f"No hay una orden local de {self.name} que corresponda a esta cancelación.")
        if s["symbol"] not in self._config()["allowed_symbols"]:
            deny("blocked_risk", "El símbolo de la orden que se desea cancelar ya no está permitido.")
        if not s["test_mode"] and s["type"] == "LIMIT" and (
                self._config().get("test_mode", True) or self._base() != s["base_url"]):
            deny("blocked_risk", f"La orden pertenece a otro modo o servidor de {self.name}; no se cancela.")
        return s

    def _verify(self, v, o, info):
        from .trade_venues import D
        try:
            f = v.filters(o["symbol"])
            live = v.price(o["symbol"])
        except TransportError:
            deny("blocked_risk", f"No se puede verificar el importe: {self.name} no devolvió datos de mercado.")
        if info["qty"] % D(f["step_size"]) or info["qty"] < D(f["min_qty"]):
            deny("blocked_risk", f"quantity debe ser múltiplo de {f['step_size']} y al menos {f['min_qty']}.")
        if info["price"] is not None and info["price"] % D(f["tick_size"]):
            deny("blocked_risk", f"price debe ser múltiplo de {f['tick_size']}.")
        # A sell limit below market fills near the market price, so value it there.
        px = live if info["price"] is None else max(info["price"], live) if o["side"] == "SELL" else info["price"]
        notional = max(info["qty"] * px, info["notional"] or 0)
        if notional > info["cap"]:
            deny("blocked_risk", f"El importe de la orden ({decimal_text(notional)}) supera el máximo local de {decimal_text(info['cap'])}.")
        o["ref_price"] = decimal_text(live)
        return notional

    def preflight_order(self, action, external_id, record, ob, state):
        self.approval_state, self.message = state, None
        self.preflight(action, external_id, record, ob)

    def preflight(self, action, external_id, record, ob):
        self._guard()
        if action == "crear":
            o, info = self._order(ob)
            self._verify(self._venue(), o, info)
        elif action == "eliminar":
            s = self._target(external_id, ob)
            if not s["test_mode"] and s["type"] == "LIMIT":
                self._venue()
        else:
            deny("blocked_risk", f"{self.name} no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def create(self, record, ob):
        from .trade_venues import Rejected
        self._guard()
        o, info = self._order(ob)
        if record != sanitize_order(self.kind, ob["record"]):
            deny("blocked_integrity", f"La orden de {self.name} no coincide con HEL.")
        v = self._venue()
        notional = self._verify(v, o, info)
        c = self._config()
        test = c.get("test_mode", True)
        if is_fut(self.kind) and not o.get("reduce_only"):
            try:
                v.position(o["symbol"])
                mode = v._mode(o["symbol"]) if self.kind == "kucoin_futures" else None
                v.setup_margin(o["symbol"], mode, info["leverage"] or check_leverage_cap(c))
            except Rejected as e:
                deny("blocked_margin_setup", f"No se pudo configurar el apalancamiento: {e}")
        o["created"] = self.clock()
        s = {"client_order_id": o["cid"], "order_id": None, "symbol": o["symbol"], "side": o["side"],
             "type": o["kind"].upper(), "test_mode": test, "base_url": self._base(), "status": "SENDING",
             "notional_usdt": decimal_text(notional), "leg": o}
        self._put(s)
        try:
            r = v.place(dict(o))
        except Rejected as e:
            s["status"] = "REJECTED"
            self._put(s)
            deny("blocked_exchange_rejected", f"{self.name} rechazó la orden: {e}")
        s.update(order_id=r.get("xid"), status="TESTED" if test else r["state"].upper())
        self._put(s)
        self.message = (f"Orden de prueba de {self.name} validada; no se colocó ninguna orden." if test
                        else f"Orden de {self.name} enviada; estado: {s['status']}.")
        return o["cid"]

    def update(self, external_id, record, ob):
        deny("blocked_risk", f"{self.name} no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def restore(self, external_id, record, ob):
        deny("blocked_risk", f"{self.name} no vuelve a crear una orden mediante deshacer; crea una orden nueva.")

    def _noop(self, s):
        if s["test_mode"]:
            return "Orden de prueba: solo fue validada; no existe una orden abierta que cancelar."
        if s["type"] == "MARKET":
            return "Orden de mercado: no se cancela ni se revierte automáticamente."
        return None

    def delete(self, external_id, ob):
        from .trade_venues import Rejected
        self._guard()
        s = self._target(external_id, ob)
        self.message = self._noop(s)
        if self.message:
            return external_id
        v = self._venue()
        o = {**s["leg"], **({"xid": s["order_id"]} if s.get("order_id") else {})}
        try:
            cur = v.status(o)
            if cur["state"] == "open":
                cur = v.cancel(o)
                self.message = f"Orden abierta de {self.name} cancelada." if cur["state"] != "filled" else \
                    "La orden ya está completamente ejecutada; no se canceló ni se revirtió."
            else:
                self.message = f"La orden ya estaba cerrada ({cur['state']}); no se envió una cancelación."
        except Rejected as e:
            raise TransportError(None, str(e))
        s["status"] = cur["state"].upper()
        self._put(s)
        return external_id

    def dry_record(self, ob, preview):
        o, _ = self._order(ob)
        return {"client_order_id": o["cid"], "order_id": None, "symbol": o["symbol"], "side": o["side"],
                "type": o["kind"].upper(), "test_mode": preview["test_mode"], "base_url": self._base(),
                "status": "DRY_RUN", "leg": o}

    def preview(self, action, external_id, ob):
        from .trade_venues import BUILDERS
        test, base = self._config().get("test_mode", True), self._base()
        out = {"adapter": self.kind, "auth_type": "jwt_es256" if self.kind == "coinbase_spot" else "hmac_sha256",
               "test_mode": test}
        if action == "crear":
            o, info = self._order(ob)
            m, path, p = BUILDERS[self.kind]({**o, "leverage": info["leverage"]}, test)
            out.update(url=base + path, method=m, payload=p,
                       notional_usdt=None if info["notional"] is None else decimal_text(info["notional"]))
            if o["kind"] == "market":
                out["message"] = "El importe se verificará con el precio de mercado antes de enviar la orden."
            if info["leverage"] is not None:
                out["leverage"] = info["leverage"]
            return out
        if action == "eliminar":
            s = self._target(external_id, ob)
            msg = self._noop(s)
            if msg:
                return {**out, "url": None, "method": None, "payload": None, "message": msg}
            return {**out, "url": base, "method": "CANCEL", "payload": {"client_order_id": external_id, "symbol": s["symbol"]},
                    "message": "Antes de cancelar se consultará el estado de la orden."}
        deny("blocked_risk", f"{self.name} no admite actualizar órdenes; cancela la orden y crea una nueva.")


ADAPTERS = {k: type("".join(w.capitalize() for w in k.split("_")) + "Adapter", (XAdapter,), {"kind": k}) for k in X.KINDS}
