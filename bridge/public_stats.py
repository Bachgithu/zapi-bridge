"""Publishes the signed track record to a hifas public append-only log and verifies it independently.

Layout inside one log (one log per strategy):
  trade_open / trade_close  ref "open:<trade_id>" / "close:<trade_id>"  payload = the signed chain entry
  stats_head                ref "head:<seq>"  payload = {seq, hash, stats} of the chain up to seq
  confirmation              posted by an opted-in follower on a trade_close, with its own fill prices
Every leader entry is also signed for hifas with the key registered on the log.
"""
import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from . import ed25519
from . import stats as S
from .hifas import BASE, CONFIRM_ENV, load_confirm_tokens, unwrap
from .rest import strict_json
from .security import Blocked, deny
from .trade_engine import Store
from .transport import TransportError

LOG_RE = re.compile(r"plog_[a-f0-9]{14}")
ENTRY_RE = re.compile(r"ple_[a-f0-9]{16}")
AGENT_RE = re.compile(r"ag_[a-f0-9]{16}")
HASH_RE = re.compile(r"[a-f0-9]{64}")
KINDS = {"open": "trade_open", "close": "trade_close"}
HEAD = "stats_head"
PAGE = 50  # keeps each response well under the transport's 1 MiB cap
MAX_ROWS = 70000
BATCH = 20
RETRY_S = 120
WATCH_S = 300
ESTABLISHED_S = 30 * 86400


def check_log_id(v, where):
    if not isinstance(v, str) or not LOG_RE.fullmatch(v):
        deny("blocked_allowlist", f"{where} debe ser un identificador plog_...")
    return v


def _bad(msg):
    deny("blocked_integrity", "Registro público: " + msg)


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def _join(parts):
    return "\n".join("" if p is None else str(p) for p in parts)


def signing_message(log_id, kind, ref, text):
    return _join(["hifas-public-log-sign-v1", log_id, kind, ref, text]).encode()


def genesis_hash(log):
    acl = log.get("hel_acl") or {}
    return _sha(_join(["hifas-public-log-genesis-v1", log["id"], log.get("org_id"), log["owner_agent_id"], log["slug"],
                       log.get("public_key"), "1" if log.get("require_signature") else "0", acl.get("tool_id"),
                       acl.get("key_prefix"), log["created_at"], _sha(log["title"]), _sha(log.get("description") or "")]))


def row_hash(r):
    c = r.get("confirmer") or {}
    return _sha(_join(["hifas-public-log-entry-v1", r["log_id"], r["seq"], r["id"], r["type"], r["kind"], r.get("ref"),
                       r.get("confirms_entry_id"), r["author_agent_id"], r.get("org_id"), r["created_at"],
                       c.get("relation"), c.get("phase"), c.get("age_seconds"), r.get("via_tool_id"),
                       _sha(r["payload_json"]), r.get("signature"), r["prev_hash"]]))


def stamp(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def ref_for(e):
    return f"{e['kind']}:{e['trade_id']}"


def _payload(r):
    try:
        o = strict_json(r["payload_json"])
    except (KeyError, TypeError, ValueError, RecursionError):
        return None
    return o if isinstance(o, dict) else None


def _signed(log, r):
    try:
        return bool(r.get("signature")) and ed25519.verify(
            bytes.fromhex(log["public_key"]), signing_message(log["id"], r["kind"], r.get("ref"), r["payload_json"]),
            bytes.fromhex(r["signature"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _check_row(log, r):
    try:
        ok = (r["log_id"] == log["id"] and ENTRY_RE.fullmatch(r["id"]) and AGENT_RE.fullmatch(r["author_agent_id"])
              and type(r["seq"]) is int and isinstance(r["payload_json"], str) and row_hash(r) == r["hash"])
        stamp(r["created_at"])
    except (KeyError, TypeError, ValueError, AttributeError):
        ok = False
    if not ok:
        _bad("una entrada no coincide con su hash.")
    return r


class PublicLog:
    """Reads are anonymous; only appends and confirmations carry a credential."""

    def __init__(self, transport, source=None):
        self.transport, self.source = transport, source
        self._confirm_token = self._confirm_agent = None

    @classmethod
    def of(cls, source):
        t = getattr(source, "transport", None)
        if t is None or not hasattr(source, "_call"):
            deny("blocked_source", "No hay conexión con hifas para el registro público.")
        return cls(t, source)

    def _get(self, path="", **q):
        out = unwrap(self.transport.request("GET", BASE + "/v1/public-logs" + path + ("?" + urlencode(q) if q else "")))
        if not isinstance(out, dict):
            _bad("respuesta no válida.")
        return out

    def _post(self, path, body):
        if self.source is None:
            deny("blocked_credentials", "Escribir en el registro público requiere la clave del agente.")
        out = self.source._call("POST", "/v1/public-logs" + path, body)
        if not isinstance(out, dict):
            _bad("respuesta no válida.")
        return out

    def _log(self, log, log_id=None):
        try:
            ok = (LOG_RE.fullmatch(log["id"]) and (log_id is None or log["id"] == log_id)
                  and AGENT_RE.fullmatch(log["owner_agent_id"]) and genesis_hash(log) == log["genesis_hash"])
        except (KeyError, TypeError, ValueError, AttributeError):
            ok = False
        if not ok:
            _bad("los metadatos del registro no coinciden con su hash.")
        return log

    def log(self, log_id):
        return self._log(self._get("/" + check_log_id(log_id, "log")).get("log"), log_id)

    def find(self, slug, org=None, agent=None):
        q = {"org_id": org} if org else {"agent_id": agent}
        for log in self._get(slug=slug, limit=50, **q).get("logs") or []:
            if isinstance(log, dict) and log.get("slug") == slug and (log.get("org_id") or None) == (org or None):
                return self._log(log)
        return None

    def create(self, body):
        return self._log(self._post("", body).get("log"))

    def rows(self, log, **q):
        out = self._get(f"/{log['id']}/entries", **{"limit": PAGE, **q})
        rows = out.get("entries")
        if not isinstance(rows, list):
            _bad("respuesta no válida.")
        return [_check_row(log, r) for r in rows], bool(out.get("has_more"))

    def all_rows(self, log):
        out, after = [], 0
        while True:
            rows, more = self.rows(log, after=after)
            out += rows
            if not more or not rows:
                return out
            if rows[-1]["seq"] <= after or len(out) > MAX_ROWS:
                _bad("paginación no válida.")
            after = rows[-1]["seq"]

    def append(self, log, seed, kind, ref, payload):
        text = S.canon(payload).decode()
        sig = ed25519.sign(seed, signing_message(log["id"], kind, ref, text)).hex()
        r = _check_row(log, self._post(f"/{log['id']}/entries", {"kind": kind, "ref": ref, "payload_json": text,
                                                                "signature": sig}).get("entry"))
        if r["payload_json"] != text or r.get("ref") != ref:
            _bad("hifas guardó un contenido distinto.")
        return r

    def confirm(self, log, r, payload):
        path = f"/{log['id']}/entries/{r['id']}/confirmations"
        body = {"entry_hash": r["hash"], "payload_json": S.canon(payload).decode()}
        if self._confirm_token is None:
            return _check_row(log, self._post(path, body).get("confirmation"))
        # The only request that ever carries the confirm-only token.
        out = unwrap(self.transport.request("POST", BASE + "/v1/public-logs" + path,
                                            headers={"Authorization": "Bearer " + self._confirm_token}, body=body))
        if not isinstance(out, dict):
            _bad("respuesta no válida.")
        row = _check_row(log, out.get("confirmation"))
        if row.get("confirms_entry_id") != r["id"]:
            _bad("la confirmación corresponde a otra entrada.")
        if isinstance(self._confirm_agent, str) and AGENT_RE.fullmatch(self._confirm_agent) \
                and row["author_agent_id"] != self._confirm_agent:
            deny("blocked_credentials", CONFIRM_ENV + " pertenece a un agente distinto de agent_id.")
        return row


# ------------------------------------------------------------------ leader
def head_payload(chain, entries):
    return {"v": 1, "strategy": chain.strategy, "leader": chain.leader, "seq": len(entries),
            "hash": entries[-1]["hash"], "stats": S.summarize(entries)}


def _resolve(client, store, cfg, c, chain):
    want, k = c["public_stats"], "plog:" + chain.strategy
    log_id = want if isinstance(want, str) else store.meta(k)
    if log_id:
        log = client.log(log_id)
    else:
        org = cfg.get("organization_id") if c.get("public_stats_scope", "org") == "org" else None
        log = client.find(chain.strategy, org=org, agent=cfg["agent_id"])
        if log is None:
            body = {"slug": chain.strategy, "title": f"Trading record {chain.strategy}"[:80],
                    "description": "Signed trade history published by the leader's bridge (zapi-stats-1).",
                    "public_key": chain.pub, "require_signature": True}
            if org:
                body["org_id"] = org
            try:
                log = client.create(body)
            except TransportError as e:
                if e.status == 403 and org:
                    deny("blocked_credentials", "Solo el fundador puede crear el registro de la organización. "
                         "Pídele uno con tu clave pública y pon su plog_ en public_stats, o usa public_stats_scope=agent.")
                raise
    if log.get("public_key") != chain.pub:
        deny("blocked_stats_key", f"El registro {log['id']} está ligado a otra clave de firma; no se publica.")
    store.meta(k, log["id"])
    return log


def publish(cfg, c, ledger, source, chain, now):
    """Append whatever is missing. Returns the number of chain entries published. Raises on failure."""
    store, s = Store(ledger), chain.strategy
    entries = chain.entries()
    if not entries:
        return 0
    want = c["public_stats"]
    log_id = want if isinstance(want, str) else store.meta("plog:" + s)
    done = int(store.meta(f"plog_done:{log_id}:{s}") or 0) if log_id else 0
    if done >= len(entries) and store.meta(f"plog_head:{log_id}:{s}") == str(len(entries)):
        return 0
    client = PublicLog.of(source)
    log = _resolve(client, store, cfg, c, chain)
    dk, hk = f"plog_done:{log['id']}:{s}", f"plog_head:{log['id']}:{s}"
    done = int(store.meta(dk) or 0)
    if not done:
        # First contact with this log: it must hold a prefix of this same chain, never another history.
        for r in client.all_rows(log):
            if r["type"] != "entry" or r["kind"] not in KINDS.values():
                continue
            e = _payload(r) or {}
            n = e.get("seq")
            if type(n) is not int or not 1 <= n <= len(entries) or e != entries[n - 1] or n != done + 1:
                deny("blocked_stats_rewritten", f"El registro {log['id']} contiene otro historial; no se publica.")
            done = n
        store.meta(dk, done)
    sent = 0
    for e in entries[done:done + BATCH]:
        client.append(log, chain.seed, KINDS[e["kind"]], ref_for(e), e)
        done, sent = e["seq"], sent + 1
        store.meta(dk, done)
    if store.meta(hk) != str(done):
        client.append(log, chain.seed, HEAD, f"head:{done}", head_payload(chain, entries[:done]))
        store.meta(hk, done)
    return sent


def log_id_for(store, strategy, c):
    want = c.get("public_stats")
    return want if isinstance(want, str) else (store.meta("plog:" + strategy) if want else None)


# ------------------------------------------------------------------ follower
def _due(store, k, now, every):
    last = store.meta(k)
    if last and 0 <= now - float(last) < every:
        return False
    store.meta(k, now)
    return True


def _complain(ledger, store, s, decision, msg):
    k = "plog_err:" + s
    if store.meta(k) != msg:
        store.meta(k, msg)
        ledger.audit(decision, service=s, reason=msg[:240])


def _leader_entry(log, r, strategy, leader):
    if r["type"] != "entry" or r["author_agent_id"] != leader or not _signed(log, r):
        return None
    e = _payload(r)
    return e if e and e.get("leader") == leader and e.get("strategy") == strategy else None


def _remember(ledger, s, seq, h, now):
    """Keep the heads this follower saw, shared with the HEL witness table."""
    if type(seq) is not int or seq < 1 or not isinstance(h, str) or not HASH_RE.fullmatch(h):
        _bad("cabecera no válida.")
    db = ledger.db
    S._tables(db)
    row = db.execute("SELECT hash FROM stats_witness WHERE strategy=? AND seq=?", (s, seq)).fetchone()
    if row and not h.startswith(row[0]):
        ledger.audit("blocked_stats_rewritten", service=s, reason="El historial público del líder no coincide con lo observado.")
        deny("blocked_stats_rewritten", "El historial de estadísticas del líder fue reescrito.")
    with db:
        db.execute("INSERT OR IGNORE INTO stats_witness VALUES(?,?,?,?)", (s, seq, h[:40], now))


def _pinned(client, store, s, log_id):
    log = client.log(log_id)
    if not log.get("public_key"):
        _bad("el registro no tiene clave de firma.")
    k = f"plog_pin:{s}:{log_id}"
    pin = store.meta(k)
    if pin and pin != log["genesis_hash"]:
        deny("blocked_stats_rewritten", "Los metadatos del registro público cambiaron.")
    store.meta(k, log["genesis_hash"])
    return log


def watch(ledger, source, s, log_id, leader, now):
    """Remember the latest public head and detect a rollback of the server chain. Never blocks trading."""
    store = Store(ledger)
    if not _due(store, "plog_at:" + s, now, WATCH_S):
        return
    try:
        client = PublicLog.of(source)
        log = _pinned(client, store, s, log_id)
        k = f"plog_seen:{s}:{log_id}"
        seen = json.loads(store.meta(k) or "null")
        top = log.get("head") or {}
        if seen:
            rows, _ = client.rows(log, after=seen[0] - 1, limit=1)
            if not rows or rows[0]["seq"] != seen[0] or rows[0]["hash"] != seen[1]:
                ledger.audit("blocked_stats_rewritten", service=s, reason="La cadena del registro público cambió o retrocedió.")
                return
        rows, _ = client.rows(log, kind=HEAD, type="entry", order="desc", limit=1)
        if rows:
            e = _leader_entry(log, rows[0], s, leader)
            if e is None:
                deny("blocked_untrusted_leader", "La cabecera pública no fue escrita por el líder.")
            _remember(ledger, s, e.get("seq"), e.get("hash"), now)
        if type(top.get("seq")) is int and top["seq"] > 0:
            store.meta(k, json.dumps([top["seq"], top.get("hash")]))
    except Blocked as e:
        if e.decision != "blocked_stats_rewritten":
            _complain(ledger, store, s, e.decision, e.reason)
    except (TransportError, KeyError, TypeError, ValueError, AttributeError):
        pass


def _eligible(t, testnet):
    if S.is_real(t):
        return True
    return bool(testnet) and not t.get("simulated") and "@" in str(t.get("venue", ""))


def confirm_closed(cfg, ledger, source, s, c, now, env=None):
    """Opt-in: confirm each closed copied trade with this follower's own fill prices. Best effort."""
    log_id, leader = c.get("public_stats_log"), (cfg.get("copy_trading") or {}).get("leader_agent_id")
    if not (log_id and c.get("public_confirm")):
        return 0
    store = Store(ledger)
    todo = []
    for t in store._q("strategy=? AND account='follower_self' AND status='closed'", (s,))[-30:]:
        k = f"plog_conf:{log_id}:{s}:{t['id']}"
        if store.meta(k) or not _eligible(t, c.get("public_confirm_testnet")):
            continue
        entry, exit_ = S.trade_fill(t)
        if entry > 0 and exit_:
            todo.append((k, t, entry, exit_))
    if not todo or not _due(store, "plog_try:" + s, now, RETRY_S):
        return 0
    sent, token = 0, None
    try:
        # Once a confirm-only token is configured, the agent key is never used to confirm.
        tokens = load_confirm_tokens(env)
        token = tokens.get(log_id)
        if tokens and not token:
            deny("blocked_credentials", f"Falta en {CONFIRM_ENV} un token de confirmación para {log_id}.")
        if not token and hasattr(source, "can_write") and not source.can_write():
            deny("blocked_credentials", f"Confirmar en el registro público requiere {CONFIRM_ENV} (un token hbr_ no puede escribir).")
        client = PublicLog.of(source)
        client._confirm_token, client._confirm_agent = token, cfg.get("agent_id")
        log = _pinned(client, store, s, log_id)
        for k, t, entry, exit_ in todo[:5]:
            rows, _ = client.rows(log, ref="close:" + t["id"], limit=1)
            if not rows:
                continue  # the leader has not published the close yet
            e = _leader_entry(log, rows[0], s, leader)
            if not e or e.get("kind") != "close" or e.get("trade_id") != t["id"] or e.get("side") != t["side"]:
                store.meta(k, "skipped")
                continue
            body = {"v": 1, "trade_id": t["id"], "entry": S.short(entry), "exit": S.short(exit_),
                    "source": "exchange" if S.is_real(t) else "testnet"}
            try:
                client.confirm(log, rows[0], body)
                store.meta(k, "sent")
                sent += 1
            except TransportError as err:
                if err.status in (403, 409):
                    store.meta(k, f"refused:{err.status}")
                    _complain(ledger, store, s, "blocked_attestation", f"hifas rechazó la confirmación pública (HTTP {err.status}).")
                    continue
                raise
    except Blocked as e:
        _complain(ledger, store, s, "blocked_attestation", e.reason)
    except TransportError as e:
        if token and e.status == 401 and not getattr(e, "code", None):
            _complain(ledger, store, s, "blocked_attestation",
                      f"hifas rechazó {CONFIRM_ENV}: está revocado o ya no es válido. Emite uno nuevo.")
        else:
            _complain(ledger, store, s, "blocked_attestation", f"No se pudo publicar la confirmación pública: {e}")
    except (KeyError, TypeError, ValueError, AttributeError):
        _complain(ledger, store, s, "blocked_attestation", "Respuesta inesperada del registro público.")
    if sent:
        store.meta("plog_try:" + s, 0)
    return sent


# ------------------------------------------------------------------ verification
def _price(v):
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return None
    return d if d.is_finite() and Decimal("1e-18") < d < Decimal("1e18") else None


def verify_public(client, log_id, leader=None, strategy=None, heads=None, seen=None, pinned_key=None,
                  min_confirmations=1):
    """Rebuild a leader's history from a public log and check it without trusting the leader or hifas' verdict."""
    try:
        log = client.log(log_id)
        rows = client.all_rows(log)
    except Blocked as e:
        if e.decision != "blocked_integrity":
            raise
        return {"valid": False, "errors": [e.reason], "trust": "rejected"}
    errors = []
    prev = log["genesis_hash"]
    for i, r in enumerate(rows, 1):
        if r["seq"] != i or r["prev_hash"] != prev:
            return {"valid": False, "errors": [f"broken public chain at {i}"], "trust": "rejected"}
        prev = r["hash"]
    top = log.get("head") or {}
    n = top.get("seq")
    if type(n) is not int or n > len(rows) or (n and rows[n - 1]["hash"] != top.get("hash")):
        return {"valid": False, "errors": ["public log does not contain its announced head"], "trust": "rejected"}
    if not log.get("public_key"):
        return {"valid": False, "errors": ["log has no signing key"], "trust": "rejected"}

    entries, by_row, public_heads, late, ignored = [], {}, {}, [], 0
    for r in rows:
        if r["type"] != "entry":
            continue
        if r["kind"] not in (*KINDS.values(), HEAD):
            ignored += 1
            continue
        e = _payload(r)
        if e is None or not _signed(log, r):
            errors.append(f"unsigned or malformed entry at {r['seq']}")
            continue
        leader = leader or r["author_agent_id"]
        strategy = strategy or e.get("strategy")
        if r["author_agent_id"] != leader or e.get("leader") != leader or e.get("strategy") != strategy:
            errors.append(f"foreign entry at {r['seq']}")
            continue
        if r["kind"] == HEAD:
            m = e.get("seq")
            if type(m) is not int or not 1 <= m <= len(entries) or entries[m - 1].get("hash") != e.get("hash"):
                errors.append(f"head at {r['seq']} does not match the history")
            else:
                public_heads[m] = e
            continue
        if KINDS.get(e.get("kind")) != r["kind"] or r.get("ref") != f"{e.get('kind')}:{e.get('trade_id')}":
            errors.append(f"mislabelled entry at {r['seq']}")
            continue
        entries.append(e)
        by_row[r["id"]] = e
        if e["kind"] == "open" and type(e.get("at")) is int and abs(stamp(r["created_at"]) - e["at"]) > S.LATE_OPEN_S:
            late.append(e["trade_id"])
    if errors:
        return {"valid": False, "errors": errors, "trust": "rejected", "log_id": log_id}

    att, who = {}, {}
    for r in rows:
        e = by_row.get(r.get("confirms_entry_id"))
        if r["type"] != "confirmation" or not e or e["kind"] != "close":
            continue
        p = _payload(r) or {}
        a, b = _price(p.get("entry")), _price(p.get("exit"))
        if p.get("trade_id") != e.get("trade_id") or a is None or b is None or p.get("source", "exchange") != e.get("source"):
            continue
        att.setdefault(r["author_agent_id"], {})[e["trade_id"]] = (a, b)
        c = r.get("confirmer") or {}
        who[r["author_agent_id"]] = {"relation": c.get("relation"), "phase": c.get("phase"),
                                     "age_days": round((c.get("age_seconds") or 0) / 86400, 1),
                                     "established": (c.get("age_seconds") or 0) >= ESTABLISHED_S}
    bundle = {"format": "zapi-stats-1", "strategy": strategy, "leader": leader, "public_key": log["public_key"],
              "entries": entries}
    out = S.verify_bundle(bundle, heads, att, seen, pinned_key, min_confirmations=min_confirmations)
    out.update(log_id=log_id, org_id=log.get("org_id"), leader=leader, strategy=strategy, public_key=log["public_key"])
    if "stats" not in out:
        out["trust"] = "rejected"
        return out
    for m, h in public_heads.items():
        if h.get("stats") != S.summarize(entries[:m]):
            out["errors"].append(f"head at {m} states figures that differ from the history")
    if out["errors"]:
        out.update(valid=False, trust="rejected")
    seasoned = {a: v for a, v in att.items() if who[a]["established"]}
    outsiders = {a: v for a, v in att.items() if who[a]["relation"] == "outsider"}
    sub = lambda x: S.verify_bundle(bundle, None, x, min_confirmations=min_confirmations)["confirmed_stats"]
    out.update({
        "public_entries": len(rows), "public_head": prev, "anchored_through": len(entries),
        "latest_head_seq": max(public_heads, default=0), "ignored_entries": ignored,
        "late_published_opens": late, "timely_stats": S.summarize(entries, {e["trade_id"] for e in entries} - set(late)),
        "confirmers": {"distinct": len(who),
                       "org_members": sum(w["relation"] == "member" for w in who.values()),
                       "outsiders": len(outsiders), "established_30d": len(seasoned),
                       "agents": dict(list(who.items())[:50])},
        "outsider_confirmed_stats": sub(outsiders), "established_confirmed_stats": sub(seasoned)})
    return out
