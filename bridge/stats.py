"""Tamper-evident track record for copy-trading leaders, without hifas holding exchange keys.

Three layers:
  1. The leader's bridge appends one entry per opened and per closed trade to a local SHA-256 hash
     chain, each entry signed with Ed25519. Only trades observed as real fills on a production
     exchange count; anything else is labelled and excluded from the figures.
  2. A compact head (sequence, chain hash, totals) is anchored in a HEL key. hifas stamps who wrote
     it and when. Every reader remembers the heads it has seen and detects rewrites or rollbacks.
     The full chain can instead go to a public append-only log (public_stats.py).
  3. Followers that opt in write their own fills to their own HEL key. The author of each
     attestation comes from hifas, not from the leader, so a verifier can count how many distinct
     followers saw the same entry and exit.

None of this proves the leader's own fills. See docs/VERIFIED_STATS.md for what can be faked.
"""
import hashlib
import json
import os
import re
import secrets
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import ed25519
from .policy import ApprovedState, approval_data
from .security import Blocked, deny
from .trade_engine import Store
from .trade_spec import D0, txt
from .trade_venues import D
from .transport import TransportError

GENESIS = "0" * 64
MATCH_TOLERANCE_PCT = Decimal("1")
LATE_OPEN_S = 300
ATTEST_KEEP = 3


def canon(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def q(v, places="0.0001"):
    return txt(Decimal(v).quantize(Decimal(places)))


def short(v):
    """At most 8 significant digits, for the 200-character HEL records."""
    d = Decimal(v)
    if d == 0:
        return "0"
    exp = max(-12, d.adjusted() - 7)
    return txt(d.quantize(Decimal(1).scaleb(exp)))


def outcome(side, entry, exit_, sl=None, qty=None, equity=None):
    """Gross result of a closed trade (fees and funding excluded)."""
    entry, exit_ = Decimal(entry), Decimal(exit_)
    move = (exit_ - entry) if side == "BUY" else (entry - exit_)
    out = {"return_pct": q(move / entry * 100)}
    if sl is not None and Decimal(sl) != entry:
        out["r"] = q(move / abs(entry - Decimal(sl)), "0.001")
    if qty is not None and equity:
        out["equity_return_pct"] = q(move * Decimal(qty) / Decimal(equity) * 100)
    return out


# ------------------------------------------------------------------ signing key
def load_seed(directory):
    path = Path(directory) / "stats-signing.seed"
    if path.exists():
        return bytes.fromhex(path.read_text().strip())
    path.parent.mkdir(parents=True, exist_ok=True)
    seed = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(seed.hex())
    return seed


def entry_hash(e):
    return hashlib.sha256(canon({k: v for k, v in e.items() if k not in ("hash", "sig")})).hexdigest()


class Chain:
    def __init__(self, ledger, strategy, leader):
        self.db, self.strategy, self.leader = ledger.db, strategy, leader
        self.seed = load_seed(ledger.dir)
        self.pub = ed25519.public_key(self.seed).hex()
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS stats_chain(strategy TEXT, seq INTEGER, data TEXT NOT NULL, PRIMARY KEY(strategy, seq));
        CREATE TRIGGER IF NOT EXISTS stats_no_update BEFORE UPDATE ON stats_chain BEGIN SELECT RAISE(ABORT, 'append-only'); END;
        CREATE TRIGGER IF NOT EXISTS stats_no_delete BEFORE DELETE ON stats_chain BEGIN SELECT RAISE(ABORT, 'append-only'); END;
        """)

    def entries(self):
        return [json.loads(r[0]) for r in self.db.execute(
            "SELECT data FROM stats_chain WHERE strategy=? ORDER BY seq", (self.strategy,))]

    def append(self, kind, trade_id, at, **fields):
        rows = self.entries()
        for e in rows:
            if e["kind"] == kind and e["trade_id"] == trade_id:
                return e
        e = {"v": 1, "strategy": self.strategy, "leader": self.leader, "seq": len(rows) + 1,
             "prev": rows[-1]["hash"] if rows else GENESIS, "kind": kind, "trade_id": trade_id, "at": int(at),
             **{k: v for k, v in fields.items() if v is not None}}
        e["hash"] = entry_hash(e)
        e["sig"] = ed25519.sign(self.seed, e["hash"].encode()).hex()
        with self.db:
            self.db.execute("INSERT INTO stats_chain VALUES(?,?,?)", (self.strategy, e["seq"], json.dumps(e)))
        return e

    def bundle(self):
        return {"format": "zapi-stats-1", "strategy": self.strategy, "leader": self.leader,
                "public_key": self.pub, "entries": self.entries()}


def summarize(entries, only=None):
    """Figures over closed real trades. 'only' restricts to a set of trade ids."""
    rows = [e for e in entries if e["kind"] == "close" and e.get("source") == "exchange"
            and (only is None or e["trade_id"] in only)]
    rets = [Decimal(e["return_pct"]) for e in rows]
    rs = [Decimal(e["r"]) for e in rows if e.get("r") is not None]
    wins = sum(1 for r in rets if r > 0)
    eq, peak, dd, curve = Decimal(1), Decimal(1), D0, D0
    for e in rows:
        if e.get("equity_return_pct") is not None:
            eq *= 1 + Decimal(e["equity_return_pct"]) / 100
            peak = max(peak, eq)
            dd = max(dd, (peak - eq) / peak * 100)
    for r in rs:
        curve += r
    gross_w, gross_l = sum((r for r in rets if r > 0), D0), -sum((r for r in rets if r < 0), D0)
    return {"trades": len(rows), "wins": wins,
            "win_rate_pct": q(Decimal(wins) / len(rows) * 100, "0.1") if rows else None,
            "total_r": q(curve, "0.01"), "avg_r": q(curve / len(rs), "0.01") if rs else None,
            "avg_return_pct": q(sum(rets, D0) / len(rows), "0.01") if rows else None,
            "equity_return_pct": q((eq - 1) * 100, "0.01"), "max_drawdown_pct": q(dd, "0.01"),
            "profit_factor": q(gross_w / gross_l, "0.01") if gross_l else None,
            "excluded_non_real": sum(1 for e in entries if e["kind"] == "close" and e.get("source") != "exchange")}


# ------------------------------------------------------------------ HEL head
def encode_head(entries):
    s = summarize(entries)
    last = next((e for e in reversed(entries) if e["kind"] == "close"), None)
    head = f"zs1;n={len(entries)};h={entries[-1]['hash'][:40]};t={s['trades']};w={s['wins']};r={s['total_r']};e={s['equity_return_pct']}"
    if last:
        more = f";l={last['trade_id']},{short(last['entry'])},{short(last['exit'])}"
        if len(head) + len(more) <= 200:
            head += more
    return head


def decode_head(raw):
    if not isinstance(raw, str) or not raw.startswith("zs1;") or len(raw) > 200:
        deny("blocked_sanitizer", "Cabecera de estadísticas no válida.")
    f = dict(p.split("=", 1) for p in raw.split(";")[1:] if "=" in p)
    if not re.fullmatch(r"\d{1,9}", f.get("n", "")) or not re.fullmatch(r"[0-9a-f]{40}", f.get("h", "")):
        deny("blocked_sanitizer", "Cabecera de estadísticas no válida.")
    return {"seq": int(f["n"]), "hash": f["h"], "trades": f.get("t"), "wins": f.get("w"),
            "total_r": f.get("r"), "equity_return_pct": f.get("e")}


def author(state):
    """Who hifas says wrote this key. Only server-attested provenance counts."""
    if not isinstance(state, ApprovedState):
        return None
    a = approval_data(state)
    return a.get("confirmed_by") or a.get("proposed_by")


def read_key(source, key):
    return (getattr(source, "read_key", None) or source.read)(key)


def write_key(source, key, req, record, revision=None):
    if not hasattr(source, "write_key"):
        deny("blocked_credentials", "No hay acceso de escritura a hifas.")
    if revision is None:
        cur = read_key(source, key)
        revision = cur.get("revision", 0) if isinstance(cur, dict) else 0
    source.write_key(key, req, record, revision)
    return revision + 1


# ------------------------------------------------------------------ follower side
def _tables(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS stats_witness(strategy TEXT, seq INTEGER, hash TEXT, at REAL, PRIMARY KEY(strategy, seq));
    CREATE TABLE IF NOT EXISTS stats_seen(strategy TEXT, trade_id TEXT, at REAL, PRIMARY KEY(strategy, trade_id));
    """)


def witness_event(ledger, strategy, req, ev, state, now):
    """Remember when this follower first saw each opening event."""
    if ev.get("action") != "open" or ev.get("type") == "LIMIT":
        return  # a limit entry may never fill
    _tables(ledger.db)
    at = getattr(state, "published_at", None) or now
    with ledger.db:
        ledger.db.execute("INSERT OR IGNORE INTO stats_seen VALUES(?,?,?)", (strategy, req, at))


def observe_head(ledger, strategy, leader, state, now):
    """Check authorship and that the anchored head never goes backwards or forks."""
    if state is None:
        return None
    if author(state) != leader:
        deny("blocked_untrusted_leader", "Las estadísticas no fueron escritas por el líder.")
    head = decode_head(state.get("record"))
    db = ledger.db
    _tables(db)
    row = db.execute("SELECT hash FROM stats_witness WHERE strategy=? AND seq=?", (strategy, head["seq"])).fetchone()
    top = db.execute("SELECT MAX(seq) FROM stats_witness WHERE strategy=?", (strategy,)).fetchone()[0]
    if (row and row[0] != head["hash"]) or (top is not None and head["seq"] < top):
        ledger.audit("blocked_stats_rewritten", service=strategy, reason="El historial de estadísticas del líder cambió o retrocedió.")
        deny("blocked_stats_rewritten", "El historial de estadísticas del líder fue reescrito.")
    with db:
        db.execute("INSERT OR IGNORE INTO stats_witness VALUES(?,?,?,?)", (strategy, head["seq"], head["hash"], now))
    return head


def watch_head(ledger, source, strategy, key, leader, now, every=300):
    """Periodically remember the leader's anchored head. Never interferes with trading."""
    store = Store(ledger)
    last = store.meta("head_at:" + strategy)
    if last and 0 <= now - float(last) < every:
        return
    store.meta("head_at:" + strategy, now)
    try:
        observe_head(ledger, strategy, leader, read_key(source, key), now)
    except (Blocked, TransportError):
        pass


def witnessed(ledger, strategy):
    _tables(ledger.db)
    return {r[0]: r[1] for r in ledger.db.execute("SELECT seq, hash FROM stats_witness WHERE strategy=?", (strategy,))}


def seen_opens(ledger, strategy):
    _tables(ledger.db)
    return {r[0]: r[1] for r in ledger.db.execute("SELECT trade_id, at FROM stats_seen WHERE strategy=?", (strategy,))}


def trade_fill(t):
    """(entry, exit or None) actually filled for a managed trade."""
    entry = D(t.get("avg"))
    qty = cost = D0
    for o in t["orders"]:
        if o.get("role") == "entry" or o["leg"] == "entry":
            continue
        f = D(o.get("filled"))
        px = D(o.get("avg")) or D(o.get("tp") if o.get("hit") == "tp" else o.get("stop")) or D(o.get("price"))
        if f > 0 and px > 0:
            qty += f
            cost += f * px
    return entry, (cost / qty if qty and t["status"] == "closed" else None)


def is_real(t):
    v = str(t.get("venue", ""))
    return not t.get("simulated") and production(v)


def production(env_id):
    host = env_id.partition("@")[2].lower().replace("https://", "").split("/")[0].split(":")[0]
    return host in ("fapi.binance.com", "api.binance.com", "api1.binance.com", "api2.binance.com",
                    "api3.binance.com", "api4.binance.com", "api-gcp.binance.com", "api.kraken.com",
                    "futures.kraken.com", "api.bybit.com", "api.bytick.com", "api.kucoin.com",
                    "api-futures.kucoin.com", "api.coinbase.com")


def encode_attestations(items):
    """items: [(trade_id, entry, exit|None)] newest last. No balances, sizes or identities."""
    parts = []
    for tid, entry, exit_ in reversed(items[-ATTEST_KEEP:]):
        p = f"{tid},{short(entry)},{short(exit_) if exit_ else '-'}"
        if len("za1;" + ";".join([p] + parts)) > 200:
            break
        parts.insert(0, p)
    return "za1;" + ";".join(parts) if parts else None


def decode_attestations(raw):
    if not isinstance(raw, str) or not raw.startswith("za1;") or len(raw) > 200:
        return {}
    out = {}
    for p in raw[4:].split(";"):
        bits = p.split(",")
        if len(bits) != 3:
            continue
        try:
            entry = Decimal(bits[1])
            exit_ = None if bits[2] == "-" else Decimal(bits[2])
        except InvalidOperation:
            continue
        if entry.is_finite() and entry > 0 and (exit_ is None or (exit_.is_finite() and exit_ > 0)):
            out[bits[0]] = (entry, exit_)
    return out


def publish_attestation(ledger, source, strategy, key, now):
    """Best effort: a failed attestation never affects trading."""
    store = Store(ledger)
    rows = store._q("strategy=? AND account='follower_self'", (strategy,))
    items = []
    for t in rows[-10:]:
        if not is_real(t):
            continue
        entry, exit_ = trade_fill(t)
        if entry > 0:
            items.append((t["id"], entry, exit_))
    rec = encode_attestations(items)
    k = "attest:" + strategy
    if not rec or store.meta(k) == rec:
        return False
    try:
        write_key(source, key, "a" + hashlib.sha256(rec.encode()).hexdigest()[:16], rec)
    except (Blocked, TransportError) as e:
        if store.meta(k + ":err") != rec:
            store.meta(k + ":err", rec)
            ledger.audit("blocked_attestation", service=strategy, reason=f"No se pudo publicar la confirmación: {e}"[:200])
        return False
    store.meta(k, rec)
    return True


def collect_attestations(source, keys, ledger=None, strategy=None):
    """{author: {trade_id: (entry, exit)}}. Authors come from hifas; seen ones are kept locally."""
    out = {}
    if ledger is not None:
        ledger.db.execute("CREATE TABLE IF NOT EXISTS stats_attest(strategy TEXT, who TEXT, trade_id TEXT, entry TEXT, exit TEXT, PRIMARY KEY(strategy, who, trade_id))")
    for key in keys:
        try:
            st = read_key(source, key)
        except (Blocked, TransportError):
            continue
        who = author(st)
        if not who:
            continue
        for tid, (entry, exit_) in decode_attestations(st.get("record")).items():
            out.setdefault(who, {})[tid] = (entry, exit_)
            if ledger is not None:
                with ledger.db:
                    ledger.db.execute("INSERT OR REPLACE INTO stats_attest VALUES(?,?,?,?,?)",
                                      (strategy, who, tid, txt(entry), txt(exit_) if exit_ else None))
    if ledger is not None:
        for who, tid, entry, exit_ in ledger.db.execute(
                "SELECT who, trade_id, entry, exit FROM stats_attest WHERE strategy=?", (strategy,)):
            out.setdefault(who, {})[tid] = (Decimal(entry), Decimal(exit_) if exit_ else None)
    return out


# ------------------------------------------------------------------ verification
def _near(a, b, tol):
    return abs(Decimal(a) - Decimal(b)) / Decimal(b) * 100 <= tol


def verify_bundle(bundle, heads=None, attestations=None, seen=None, pinned_key=None,
                  tolerance=MATCH_TOLERANCE_PCT, min_confirmations=1):
    """Independent check of a leader's exported history.

    heads: {seq: hash_prefix} anchored heads the verifier observed on hifas.
    attestations: output of collect_attestations.
    seen: {trade_id: time} opening events the verifier itself observed.
    """
    errors = []
    try:
        entries = bundle["entries"]
        pub_hex, leader, strategy = bundle["public_key"], bundle["leader"], bundle["strategy"]
        pub = bytes.fromhex(pub_hex)
        if not isinstance(entries, list):
            raise TypeError
    except (KeyError, TypeError, ValueError, AttributeError):
        return {"valid": False, "errors": ["malformed bundle"]}
    if pinned_key and pinned_key != pub_hex:
        errors.append("signing key differs from the pinned key")
    prev, opens, closes = GENESIS, {}, {}
    for i, e in enumerate(entries, 1):
        try:
            h = entry_hash(e)
            if e["seq"] != i or e["prev"] != prev or e["hash"] != h:
                errors.append(f"broken chain at {i}")
                break
            if e["leader"] != leader or e["strategy"] != strategy:
                errors.append(f"foreign entry at {i}")
            if not ed25519.verify(pub, h.encode(), bytes.fromhex(e["sig"])):
                errors.append(f"bad signature at {i}")
                break
            prev = h
            tid = e["trade_id"]
            if e["kind"] == "open":
                if tid in opens:
                    errors.append(f"duplicate open {tid}")
                opens[tid] = e
            elif e["kind"] == "close":
                o = opens.get(tid)
                if not o or tid in closes:
                    errors.append(f"close without a single open: {tid}")
                    continue
                closes[tid] = e
                if any(e.get(k) != o.get(k) for k in ("symbol", "side", "entry", "stop_loss", "source")):
                    errors.append(f"close contradicts its open: {tid}")
                calc = outcome(o["side"], o["entry"], e["exit"], o.get("stop_loss"))
                if calc["return_pct"] != e.get("return_pct") or calc.get("r") != e.get("r"):
                    errors.append(f"inconsistent result: {tid}")
                if e.get("equity_return_pct") is not None:
                    if o.get("exposure") is None or q(Decimal(calc_raw(o, e)) * Decimal(o["exposure"])) != e["equity_return_pct"]:
                        errors.append(f"inconsistent equity return: {tid}")
            else:
                errors.append(f"unknown entry kind at {i}")
        except (KeyError, TypeError, ValueError, InvalidOperation, ArithmeticError, AttributeError):
            errors.append(f"malformed entry at {i}")
            break
    if errors:
        return {"valid": False, "errors": errors}
    anchored = 0
    for seq, prefix in (heads or {}).items():
        seq = int(seq)
        if seq < 1 or seq > len(entries) or not entries[seq - 1]["hash"].startswith(prefix):
            errors.append(f"history does not match the head anchored at {seq}")
        else:
            anchored = max(anchored, seq)
    for tid, at in (seen or {}).items():
        o = opens.get(tid)
        if o is None:
            errors.append(f"observed trade missing from history: {tid}")
        elif abs((o["signaled_at"] if type(o.get("signaled_at")) is int else o["at"]) - at) > LATE_OPEN_S:
            errors.append(f"opening time differs from what was observed: {tid}")
    tol = Decimal(str(tolerance))
    per, confirmed = {}, set()
    for tid, c in closes.items():
        match = differ = 0
        for who, items in (attestations or {}).items():
            if who == leader or tid not in items:
                continue
            entry, exit_ = items[tid]
            if exit_ is None:
                continue
            if _near(entry, c["entry"], tol) and _near(exit_, c["exit"], tol):
                match += 1
            else:
                differ += 1
        per[tid] = {"matching_followers": match, "differing_followers": differ}
        if match >= min_confirmations and match > differ:
            confirmed.add(tid)
    real = [t for t, c in closes.items() if c.get("source") == "exchange"]
    return {"valid": not errors, "errors": errors, "entries": len(entries), "anchored_through": anchored,
            "open_trades": len(set(opens) - set(closes)), "stats": summarize(entries),
            "confirmed_stats": summarize(entries, confirmed), "per_trade": per,
            "trust": "rejected" if errors else "no_real_trades" if not real else
                     "follower_confirmed" if all(t in confirmed for t in real) else
                     "partially_confirmed" if any(t in confirmed for t in real) else "self_reported"}


def calc_raw(o, e):
    entry, exit_ = Decimal(o["entry"]), Decimal(e["exit"])
    return ((exit_ - entry) if o["side"] == "BUY" else (entry - exit_)) / entry * 100
