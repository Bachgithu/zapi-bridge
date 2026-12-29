"""Offline preview venue used by --dry-run."""
from decimal import Decimal

from .security import deny
from .trade_sim import SimVenue
from .trade_spec import txt
from .trade_venues import BUILDERS, CAPS, D, build_margin, local_limits, st



class SimulatedPreview(SimVenue):
    """Offline dry run: no network, no credentials. Uses a notional 10,000 balance and records the
    requests that would be built."""

    preview = True

    def __init__(self, adapter, ev=None, trade=None):
        kind = adapter._kind()
        if kind not in CAPS:
            deny("blocked_allowlist", "Las operaciones gestionadas requieren un adaptador de exchange.")
        from .exchanges import require_enabled
        require_enabled(kind)
        ev = ev or {}
        ref = ev.get("price") or ev.get("entry_price") or ev.get("stop_loss")
        px = D(ref) if ref not in (None, "breakeven") else Decimal(100)
        if ref and not (ev.get("price") or ev.get("entry_price")):
            px = px * (Decimal("1.02") if ev.get("side") == "BUY" else Decimal("0.98"))
        if trade:
            # No market data offline: assume a price that sits on the valid side of the requested change.
            up = Decimal(1) if trade["side"] == "BUY" else Decimal(-1)
            px = D(trade.get("avg") or trade["entry"])
            if ref:
                px = (D(ref) if ref != "breakeven" else px)
                action = ev["action"]
                px = px * (1 + up / 100) if action == "move_stop" else px * (1 - up / 100) if action == "modify_tp" else px
            elif ev.get("take_profits"):
                px = D(ev["take_profits"][0]["price"]) * (1 - up / 100)
            if (ev.get("trailing") or {}) and ev["trailing"].get("activation_price"):
                px = min(px * up, D(ev["trailing"]["activation_price"]) * (1 - up / 100) * up) * up
        tick = txt(Decimal(1).scaleb(min(0, px.adjusted() - 5)))
        super().__init__(kind, 10000, px, step="0.000001", tick=trade["f"]["tick_size"] if trade else tick, min_notional="0", simulated=True,
                         limits=local_limits(kind, adapter.cfg["service_adapters"][adapter.service]))
        self.dry = adapter
        if trade:
            self.positions[trade["symbol"]] = D(trade["remaining"]) * (1 if trade["side"] == "BUY" else -1)

    def place(self, o):
        m, path, p = BUILDERS[self.kind](dict(o))
        res = st("filled", D(o["qty"]), D(o.get("price") or o.get("ref_price"))) if o["kind"] in ("market", "limit") else st("open")
        self.dry.operations.append({"action": "crear", "external_id": o["cid"], "adapter": self.kind, "url": path,
                                    "method": m, "test_mode": True, "payload": p,
                                    "message": "Vista previa sin red con capital ficticio de 10000."})
        return {"xid": o["cid"], **res}

    def status(self, o):
        return st(o["state"] if o["state"] != "sending" else "cancelled", D(o.get("filled")), D(o.get("avg")))

    def cancel(self, o):
        return st("cancelled", D(o.get("filled")), D(o.get("avg")))

    def setup_margin(self, symbol, mode, leverage):
        for m, path, p in build_margin(self.kind, symbol, mode, leverage):
            self.dry.operations.append({"action": "crear", "external_id": None, "adapter": self.kind, "url": path,
                                        "method": m, "test_mode": True, "payload": p,
                                        "message": "Vista previa de margen y apalancamiento."})
