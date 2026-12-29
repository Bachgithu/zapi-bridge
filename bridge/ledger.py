try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path

from .security import deny

def now_iso():
    return datetime.now(timezone(timedelta(hours=-5))).isoformat()

def packaged_binding(cfg):
    from .security import telegram_target
    identity = {k: cfg.get(k) for k in (
        "agent_id", "organization_id", "place_id", "tool_id", "tool_version", "definition_hash")}
    destinations = {}
    services = cfg.get("services", [])
    if "servicio_calendario" in services:
        destinations["servicio_calendario"] = cfg.get("calendar_id")
    if "servicio_github" in services:
        destinations["servicio_github"] = cfg.get("github_repo")
    if "servicio_telegram" in services:
        destinations["servicio_telegram"] = telegram_target(cfg)
    if "servicio_webhook" in services:
        destinations["servicio_webhook"] = cfg.get("webhook_url")
    for service in services:
        options = cfg.get("service_adapters", {}).get(service)
        if not options:
            continue
        if options.get("adapter") == "rest_api":
            base = options.get("endpoint_url")
            destinations[service] = {
                "adapter": "rest_api",
                **{a: options.get(a + "_url") or base for a in ("create", "update", "delete")},
            }
        elif options.get("adapter") in ("binance_spot", "binance_futures", "kraken_spot", "kraken_futures", "bybit_spot", "bybit_futures", "kucoin_spot", "kucoin_futures", "coinbase_spot"):
            destinations[service] = {"adapter": options.get("adapter")}
    return {"packaged": 1, "identity": identity, "destinations": destinations}

class Ledger:
    def __init__(self, directory, mode, cfg):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.dir, 0o700)
        self.path = self.dir / f"ledger-{mode}.sqlite3"
        self.audit_path = self.dir / "audit.jsonl"
        self.mode = mode
        self.db = sqlite3.connect(self.path, timeout=10)
        os.chmod(self.path, 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS entries (
            service TEXT NOT NULL,
            revision INTEGER NOT NULL,
            request_id TEXT NOT NULL,
            status TEXT NOT NULL,
            action TEXT NOT NULL,
            external_id TEXT,
            created REAL NOT NULL,
            PRIMARY KEY(service, revision, request_id)
        );
        CREATE TABLE IF NOT EXISTS resources (
            service TEXT PRIMARY KEY,
            external_id TEXT,
            active INTEGER NOT NULL,
            revision INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS writes (at REAL NOT NULL, scope TEXT NOT NULL DEFAULT 'global');
        CREATE TABLE IF NOT EXISTS mirror_entries (
            master_service TEXT NOT NULL,
            master_request_id TEXT NOT NULL,
            subaccount_id TEXT NOT NULL,
            target_service TEXT NOT NULL,
            status TEXT NOT NULL,
            quantity TEXT,
            external_id TEXT,
            reason TEXT,
            created REAL NOT NULL,
            PRIMARY KEY(master_service, master_request_id, subaccount_id)
        );
        CREATE TABLE IF NOT EXISTS policy_blocks (
            service TEXT NOT NULL,
            revision INTEGER NOT NULL,
            request_id TEXT NOT NULL,
            PRIMARY KEY(service, revision)
        );
        """)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(writes)").fetchall()}
        if "scope" not in cols:
            self.db.execute("ALTER TABLE writes ADD COLUMN scope TEXT NOT NULL DEFAULT 'global'")
        binding_data = {
            k: cfg[k] for k in ["agent_id", "place_id", "tool_id", "tool_version",
                                "definition_hash", "calendar_id", "github_repo"]
            if k in cfg or k not in ("calendar_id", "github_repo")
        }
        if "servicio_telegram" in cfg.get("services", []):
            binding_data["telegram"] = {
                "channel": cfg["telegram_channel"],
                "chat_id": cfg["telegram_chat_id"],
                "bot_id": cfg.get("telegram_bot_id"),
            }
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS telegram_messages (
                service TEXT PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                active INTEGER NOT NULL
            );
            """)
        if "organization_id" in cfg:
            binding_data["organization_id"] = cfg["organization_id"]
        self.cfg = cfg
        if cfg.get("packaged") is True:
            self._bind_packaged(cfg)
        else:
            binding = json.dumps(binding_data, sort_keys=True)
            row = self.db.execute("SELECT v FROM meta WHERE k='binding'").fetchone()
            if row is None:
                with self.db:
                    self.db.execute("INSERT INTO meta(k,v) VALUES('binding',?)", (binding,))
            elif row["v"] != binding:
                self.db.close()
                deny("blocked_allowlist", "El registro local pertenece a otro agente, herramienta o destino.")

    def _bind_packaged(self, cfg):
        wanted = packaged_binding(cfg)
        failed = False
        try:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT v FROM meta WHERE k='binding'").fetchone()
            if row is None:
                self.db.execute("INSERT INTO meta(k,v) VALUES('binding',?)",
                                (json.dumps(wanted, sort_keys=True),))
            else:
                old = json.loads(row["v"])
                if old.get("packaged") != 1 or old.get("identity") != wanted["identity"]:
                    failed = True
                else:
                    dest = old["destinations"]
                    for service, target in wanted["destinations"].items():
                        if service in dest and dest[service] != target:
                            failed = True
                        dest[service] = target
                    if not failed:
                        self.db.execute("UPDATE meta SET v=? WHERE k='binding'",
                                        (json.dumps(old, sort_keys=True),))
            if failed:
                self.db.rollback()
            else:
                self.db.commit()
        except Exception:
            self.db.rollback()
            self.db.close()
            raise
        if failed:
            self.db.close()
            deny("blocked_allowlist", "El registro local pertenece a otro agente, herramienta o destino. Restaura la configuración anterior o usa otra carpeta del puente.")

    @contextmanager
    def lock(self):
        path = self.dir / "bridge.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                deny("blocked_concurrent", "Otra ejecución del puente está activa.")
            try:
                yield
            finally:
                if fcntl is None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)

    def audit(self, decision, service=None, revision=None, request_id=None, reason=None, **extra):
        event = {
            "at": now_iso(),
            "mode": self.mode,
            "decision": decision,
            "service": service if isinstance(service, str) and len(service) <= 40 else None,
            "revision": revision if type(revision) is int else None,
            "request_id": request_id if isinstance(request_id, str) and len(request_id) <= 40 else None,
        }
        if reason:
            event["reason"] = reason
        event.update(extra)
        fd = os.open(self.audit_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (json.dumps(event, ensure_ascii=False) + "\n").encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        return event

    def entry(self, service, revision, request_id):
        return self.db.execute(
            "SELECT * FROM entries WHERE service=? AND revision=? AND request_id=?",
            (service, revision, request_id)).fetchone()

    def resource(self, service):
        return self.db.execute("SELECT * FROM resources WHERE service=?", (service,)).fetchone()

    def pending(self, service):
        return self.db.execute(
            "SELECT * FROM entries WHERE service=? AND status='pending'", (service,)).fetchone()

    def record_policy_block(self, service, revision, request_id):
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO policy_blocks(service,revision,request_id) VALUES(?,?,?)",
                (service, revision, request_id))

    def only_policy_blocks(self, service, last, revision):
        if revision <= last + 1:
            return False
        count = self.db.execute(
            "SELECT COUNT(*) FROM policy_blocks WHERE service=? AND revision>? AND revision<?",
            (service, last, revision)).fetchone()[0]
        return count == revision - last - 1

    def request_used(self, service, request_id):
        return self.db.execute(
            "SELECT 1 FROM entries WHERE service=? AND request_id=?", (service, request_id)).fetchone() is not None

    def check_rate(self, cfg, now, scope="global", max_per_minute=None, max_per_hour=None):
        if scope == "global":
            minute = self.db.execute("SELECT COUNT(*) FROM writes WHERE at>?", (now - 60,)).fetchone()[0]
            hour = self.db.execute("SELECT COUNT(*) FROM writes WHERE at>?", (now - 3600,)).fetchone()[0]
        else:
            minute = self.db.execute("SELECT COUNT(*) FROM writes WHERE scope=? AND at>?", (scope, now - 60)).fetchone()[0]
            hour = self.db.execute("SELECT COUNT(*) FROM writes WHERE scope=? AND at>?", (scope, now - 3600)).fetchone()[0]
        cap_min = cfg.get("max_writes_per_minute", 3) if max_per_minute is None else max_per_minute
        cap_hr = cfg.get("max_writes_per_hour", 10) if max_per_hour is None else max_per_hour
        if minute >= cap_min:
            deny("blocked_rate_limit", "Se alcanzó el máximo de escrituras por minuto.")
        if hour >= cap_hr:
            deny("blocked_rate_limit", "Se alcanzó el máximo de escrituras por hora.")

    def record_write(self, now, scope="global"):
        with self.db:
            self.db.execute("INSERT INTO writes(at, scope) VALUES(?, ?)", (now, scope))

    def mirror_entry(self, master_service, master_request_id, subaccount_id):
        return self.db.execute(
            "SELECT * FROM mirror_entries WHERE master_service=? AND master_request_id=? AND subaccount_id=?",
            (master_service, master_request_id, subaccount_id),
        ).fetchone()

    def record_mirror(self, master_service, master_request_id, subaccount_id, target_service, status, quantity, external_id, reason, now):
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO mirror_entries(master_service,master_request_id,subaccount_id,target_service,status,quantity,external_id,reason,created) VALUES(?,?,?,?,?,?,?,?,?)",
                (master_service, master_request_id, subaccount_id, target_service, status, quantity, external_id, reason, now),
            )

    def begin(self, ob, now, scope="global"):
        with self.db:
            self.db.execute(
                "INSERT INTO entries(service,revision,request_id,status,action,created) VALUES(?,?,?,?,?,?)",
                (ob["service"], ob["revision"], ob["request_id"], "pending", ob["action_applied"], now))
            self.db.execute("INSERT INTO writes(at, scope) VALUES(?, ?)", (now, scope))

    def telegram_message(self, service):
        return self.db.execute(
            "SELECT * FROM telegram_messages WHERE service=?", (service,)).fetchone()

    def telegram_message_used(self, message_id):
        return self.db.execute(
            """SELECT 1 FROM entries WHERE service='servicio_telegram'
               AND status='applied' AND action='crear' AND external_id=?""",
            (str(message_id),)).fetchone() is not None

    def finish(self, ob, external_id, active):
        with self.db:
            if ob["service"] == "servicio_telegram":
                if active:
                    from .security import telegram_target, sanitize_record
                    TELEGRAM_CHAT_ID = telegram_target(self.cfg)["chat_id"]
                    record = sanitize_record("servicio_telegram", ob["record"])
                    self.db.execute(
                        """INSERT INTO telegram_messages(service,chat_id,message_id,text,active)
                           VALUES(?,?,?,?,1)
                           ON CONFLICT(service) DO UPDATE SET chat_id=excluded.chat_id,
                           message_id=excluded.message_id,text=excluded.text,active=1""",
                        (ob["service"], TELEGRAM_CHAT_ID, int(external_id),
                         record["title"] + "\n\n" + record["detail"]))
                else:
                    self.db.execute(
                        "UPDATE telegram_messages SET active=0 WHERE service=?", (ob["service"],))
            self.db.execute(
                "UPDATE entries SET status='applied',external_id=? WHERE service=? AND revision=? AND request_id=?",
                (None if external_id is None else str(external_id),
                 ob["service"], ob["revision"], ob["request_id"]))
            self.db.execute(
                """INSERT INTO resources(service,external_id,active,revision) VALUES(?,?,?,?)
                   ON CONFLICT(service) DO UPDATE SET external_id=excluded.external_id,
                   active=excluded.active,revision=excluded.revision""",
                (ob["service"], None if external_id is None else str(external_id),
                 1 if active else 0, ob["revision"]))

    def close(self):
        self.db.close()

def append_startup_audit(directory, mode, decision, reason):
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    event = {
        "at": now_iso(),
        "mode": mode, "decision": decision, "reason": reason
    }
    fd = os.open(d / "audit.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (json.dumps(event, ensure_ascii=False) + "\n").encode())
    finally:
        os.close(fd)
