"""Runs strategy signals on the leader's own exchange account, through the managed-trade engine.

An entry is executed here first and reaches followers only if it succeeded. Later events are
applied here first too; a close still reaches followers when the local attempt keeps failing, and
a full close keeps being retried locally.
"""
import json
from contextlib import ExitStack
from decimal import Decimal

from . import trade_router as R
from . import trade_spec as T
from .security import Blocked
from .stats import calc_raw, is_real, trade_fill
from .trade_engine import ACTIVE
from .trade_spec import D0, txt
from .trade_venues import D, Rejected
from .transport import TransportError

WAIT_S = 60          # how long a change may hold up followers while the local exchange is unavailable
RETRY_S = 5
MONITOR_S = 5
CLOSE_RETRY_S = 30


def native_symbol(c, symbol):
    return next((k.upper() for k, v in (c.get("symbol_map") or {}).items() if v.upper() == symbol), symbol)


def _source(m):
    return "exchange" if is_real(m) else "testnet" if "@" in str(m.get("venue")) and not m.get("simulated") else "simulated"


def _exits(m):
    """(quantity, cost) of every exit filled so far."""
    qty = cost = D0
    for o in m["orders"]:
        if o.get("role") == "entry" or o["leg"] == "entry":
            continue
        f = D(o.get("filled"))
        px = D(o.get("avg")) or D(o.get("tp") if o.get("hit") == "tp" else o.get("stop")) or D(o.get("price"))
        if f > 0 and px > 0:
            qty, cost = qty + f, cost + f * px
    return qty, cost


class LocalExec:
    def __init__(self, hub, lock):
        self.h, self.lock, self.db = hub, lock, hub.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS leader_exec(strategy TEXT, req TEXT, trade_id TEXT, status TEXT,
            created REAL, next_at REAL DEFAULT 0, decision TEXT, PRIMARY KEY(strategy, req))""")
        self.db.execute("CREATE TABLE IF NOT EXISTS leader_live(strategy TEXT, trade_id TEXT, target TEXT, PRIMARY KEY(strategy, trade_id))")

    def queue(self, s, req, tid, target):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO leader_live VALUES(?,?,?)", (s, tid, target))
            self.db.execute("INSERT OR IGNORE INTO leader_exec(strategy,req,trade_id,status,created) VALUES(?,?,?,'pending',?)",
                            (s, req, tid, self.h.clock()))

    def started(self, s, req):
        """True once the entry may exist on the exchange."""
        return self.h.store.get(s, req, R.LEADER_ACCOUNT) is not None

    def _set(self, s, req, status, decision=None, next_at=0):
        with self.db:
            self.db.execute("UPDATE leader_exec SET status=?, decision=?, next_at=? WHERE strategy=? AND req=?",
                            (status, decision, next_at, s, req))

    def _engine(self, s, target):
        return R.leader_engine(self.h.cfg, self.h.ledger, self.h.venues.get(target), s, target, self.h.clock)

    def _managed(self, s, tid):
        return self.h.store.get(s, tid, R.LEADER_ACCOUNT)

    # ------------------------------------------------------------ driver
    def run(self, s, c):
        rows = self.db.execute("""SELECT e.req, e.trade_id, e.created, e.next_at, q.id, q.record, q.status FROM leader_exec e
            JOIN leader_queue q ON q.strategy=e.strategy AND q.req=e.req
            WHERE e.strategy=? AND e.status='pending' ORDER BY q.id""", (s,)).fetchall()
        now = self.h.clock()
        live = self.db.execute("SELECT trade_id, target FROM leader_live WHERE strategy=?", (s,)).fetchall()
        last = self.h._meta("exec_at:" + s) or 0
        check = bool(live) and not 0 <= now - last < MONITOR_S
        if not rows and not check:
            return []
        out = []
        with ExitStack() as st:
            try:
                st.enter_context(self.h.ledger.lock())
            except Blocked:
                return out  # a monitoring cycle is running; try again shortly
            for req, tid, created, next_at, i, record, qstatus in rows:
                if now < next_at:
                    break
                if not self._one(s, c, req, tid, created, i, T.parse(record), qstatus, out):
                    break
            if check:
                self.h._meta("exec_at:" + s, now)
                for target in {r[1] for r in live}:
                    try:
                        out += R.log_updates(self.h.ledger, self._engine(s, target), target)
                    except (Blocked, TransportError) as e:
                        self.h._once(s, "exec", f"No se pudo revisar la cuenta del líder: {e}")
            for tid, _ in live:
                self._sync(s, tid, out)
        return out

    def pending(self, s, req):
        r = self.db.execute("SELECT status FROM leader_exec WHERE strategy=? AND req=?", (s, req)).fetchone()
        return bool(r) and r[0] == "pending"

    def _exec(self, s, target, req, ev):
        try:
            return R.run_event(self._engine(s, target), self.h.cfg, s, req, ev, self.h.cfg["agent_id"])
        except Blocked as e:
            return R.block(e)

    def _audit(self, out, target, s, req, ev, res):
        out.append(R.log(self.h.ledger, res, target, {"revision": None, "request_id": req}, strategy=s,
                         action="leader_" + ev["action"]))

    def _one(self, s, c, req, tid, created, i, ev, qstatus, out):
        """Returns False to hold this strategy's later events."""
        h, now = self.h, self.h.clock()
        t = h.trade(s, tid)
        if not t or t["status"] == "dropped" or (qstatus != "queued" and not self.started(s, tid)):
            if not t and qstatus == "queued" and now - created < 5:
                return False
            self._set(s, req, "skipped")
            return True
        target = t["target"]
        local = dict(ev)
        if ev["action"] == "open":
            local["symbol"] = native_symbol(c, ev["symbol"])
            if t.get("qty"):
                for k in ("risk_pct", "equity_pct"):
                    local.pop(k, None)
                local["quantity"] = t["qty"]
            if "profile_defaults" in local:
                local["profile_defaults"] = [k for k in local["profile_defaults"] if k in local]
            m = self._managed(s, tid)
            if m is None:
                if "equity" not in t:
                    try:
                        v = h.venues.get(target)
                        if v is not None:
                            t["equity"] = txt(v.equity(local["symbol"]))
                            self._merge(s, tid, equity=t["equity"])
                    except (Blocked, TransportError, Rejected):
                        pass
                res = self._exec(s, target, req, local)
                m = self._managed(s, tid)
            else:
                res = {"decision": "applied" if m["status"] in ("open", "pending") else "blocked_uncertain"}
            if m is not None and m["status"] in ("uncertain", "closing"):
                self._set(s, req, "pending", res["decision"], now + RETRY_S)
                if res.get("reason"):
                    self._audit(out, target, s, req, ev, res)
                try:
                    out += R.log_updates(h.ledger, self._engine(s, target), target)
                except (Blocked, TransportError):
                    pass
                return False
            if m is None and res["decision"] in R.RETRY and now <= ev.get("expires_at", now):
                self._set(s, req, "pending", res["decision"], now + RETRY_S)
                return False
            self._audit(out, target, s, req, ev, res)
            if m is not None and m["status"] in ("open", "pending"):
                self._set(s, req, "done", "applied")
                self._sync(s, tid, out)
            else:
                self._set(s, req, "failed", res["decision"])
                with self.lock:
                    h._mark(i, "dropped")
                    h._drop_trade(s, tid)
                    if h.day(s)[0] == int((t["opened"] + c.get("day_utc_offset_min", 0) * 60) // 86400) and h.today(s)[0] > 0:
                        h._bump(s, trades=-1)
                out.append(h._log("leader_entry_not_published", s, req,
                                  f"La entrada no se ejecutó en la cuenta del líder ({res['decision']}); no se publica."))
            return True

        if ev["action"] == "close":
            local.pop("entry_price", None)
            local.pop("expires_at", None)
        full = ev["action"] == "close" and D(ev["close_pct"]) >= 100
        res = self._exec(s, target, req, local)
        d = res["decision"]
        if (d in R.RETRY or d == "blocked_uncertain") and now - created < WAIT_S and not self.db.execute(
                "SELECT 1 FROM trade_legs WHERE strategy=? AND request_id=? AND account=?", (s, req, R.LEADER_ACCOUNT)).fetchone():
            self._set(s, req, "pending", d, now + RETRY_S)
            return False
        self._audit(out, target, s, req, ev, res)
        self._set(s, req, "done" if d == "applied" else "failed", d)
        m = self._managed(s, tid)
        if d != "applied" and m is not None and m["status"] in ACTIVE:
            if full or (ev["action"] == "cancel_entry" and m["status"] == "pending"):
                self._merge(s, tid, close_retry=now + CLOSE_RETRY_S)
            elif ev["action"] == "cancel_entry" and m["status"] != "pending":
                # The leader's entry already filled: keep the trade alive on both sides.
                with self.lock:
                    h._mark(i, "dropped")
                    cur = h.trade(s, tid)
                    if cur["status"] == "cancelled":
                        cur["status"] = "open"
                        cur.pop("ended", None)
                        h._save(s, cur)
        return True

    def _forget(self, s, tid):
        with self.db:
            self.db.execute("DELETE FROM leader_live WHERE strategy=? AND trade_id=?", (s, tid))

    def _merge(self, s, tid, **kw):
        with self.lock:
            t = self.h.trade(s, tid)
            t.update(kw)
            self.h._save(s, t)
            return t

    # ------------------------------------------------------------ bookkeeping from real fills
    def _sync(self, s, tid, out):
        h = self.h
        t, m = h.trade(s, tid), self._managed(s, tid)
        if not t or t.get("settled") or t["status"] == "dropped":
            self._forget(s, tid)
            return
        if m is None:
            return
        if t.get("close_retry") and m["status"] in ("open", "pending") and h.clock() >= t["close_retry"]:
            n = t.get("close_tries", 0) + 1
            self._merge(s, tid, close_retry=h.clock() + CLOSE_RETRY_S, close_tries=n)
            ev = {"action": "close", "ref": tid, "close_pct": "100"}
            res = self._exec(s, t["target"], f"{tid[:30]}~r{n}", ev)
            if res["decision"] == "applied" or n == 1:
                self._audit(out, t["target"], s, tid, ev, res)
            m = self._managed(s, tid)
        with self.lock:
            t = h.trade(s, tid)
            if s not in (h.cfg.get("leader") or {}).get("strategies", {}):
                return
            entry, _ = trade_fill(m)
            filled = D(m.get("filled"))
            if entry > 0 and filled > 0 and not t.get("filled"):
                t.update(filled=True, entry=txt(entry), sl0=m.get("sl0") or t.get("sl0"), source=_source(m))
                if t.get("limit"):
                    t["signaled_at"] = int(t["opened"])
                t["opened"] = h.clock() if t.get("limit") else t["opened"]
                eq = D(t.get("equity"))
                t.pop("exposure", None)
                if eq > 0:
                    t["exposure"] = txt((filled * entry / eq).quantize(Decimal("0.000001")))
                h._chain_open(s, t)
            qty, cost = _exits(m)
            if t.get("filled") and t.get("exposure") and qty > 0:
                pnl = calc_raw(t, {"exit": cost / qty}) * D(t["exposure"]) * min(Decimal(1), qty / filled)
                delta = pnl - D(t.get("pnl"))
                if delta:
                    h._bump(s, pnl=delta)
                    t["pnl"] = txt(pnl)
            if m["status"] not in ACTIVE:
                t["settled"] = True
                if t.get("filled"):
                    t["status"], t["left"] = "closed", "0"
                    if qty > 0:
                        t["exit"] = txt((cost / qty).quantize(Decimal("0.000000000001")))
                        h._chain_close(s, t)
                else:
                    t["status"] = "cancelled"
                # Ended on the exchange (SL, TP, manual close): tell followers, unless a close is already queued.
                if not t.get("ended"):
                    t["ended"] = True
                    # A full close also cancels followers' pending entries and exits any that filled.
                    ev = {"action": "close", "ref": tid, "close_pct": "100"}
                    h._enqueue(s, h.new_id(s, "end:" + tid), T.encode(ev))
            h._save(s, t)
            if t.get("settled"):
                self._forget(s, tid)
            h.check_limits(s)
