"""True Copy-Trading Follower Mode for ZAPI Bridge (non-custodial, generic for any hifas org).

Architecture:
  - Leader (owner agent) publishes master orders with % sizing (risk_pct + stop_loss, or equity_pct)
    to a strategy key in the generic HEL v5.0.0 tool.
  - Each Follower runs their OWN ZAPI Bridge on their OWN computer with their OWN exchange account
    and trade-only API keys (no withdrawal). The leader NEVER holds follower keys or funds.
  - Follower subscribes to the leader's strategy, opts in locally, sets their own risk caps
    (max_risk_pct, max_notional_usdt, max_leverage, allowed_symbols, allowed_sides, pause/kill),
    reads their own equity, sizes and executes, and optionally reports anonymized or leader-visible
    execution status back to HEL (never keys or balances).
  - Stop loss, partial take profits and trailing stops are placed on the follower's exchange, and
    later leader events (move stop, modify TP, cancel entry, close) are mirrored. See trade_engine.
"""
import hashlib
import math
import re
import time

from .policy import PolicyBlocked, approval_data, audit_actors
from .security import Blocked, configured_services, deny, require_live, validate_outbox
from .subaccounts import SIDES, SIZING_MODES, SYMBOL_RE, valid_agent
from .transport import TransportError

from . import trade_router as R
from .trade_spec import GUARD_KEYS, check_guards

ORG_RE = re.compile(r"org_[a-f0-9]{14}")
REPORTING_MODES = ("none", "anonymized", "leader_visible")
COPY_KEYS = {"leader_organization_id", "leader_agent_id", "strategies"}
STRATEGY_KEYS = {
    "enabled",
    "target_service",
    "sizing_mode",
    "risk_pct",
    "max_risk_pct",
    "equity_pct",
    "max_equity_pct",
    "max_notional_usdt",
    "max_leverage",
    "allowed_symbols",
    "allowed_sides",
    "status_reporting",
    "history_slots",
    "attest_key",
    "stats_key",
    "public_stats_log",
    "public_confirm",
    "public_confirm_testnet",
} | GUARD_KEYS
DEFAULT_HISTORY = 8  # also the maximum; hifas follow tokens read <strategy>__h0..__h7


def _check_pos(v, field, maximum=None):
    if type(v) not in (int, float) or not math.isfinite(v) or v <= 0:
        deny("blocked_risk", f"{field} debe ser un número positivo y finito.")
    if maximum is not None and v > maximum:
        deny("blocked_risk", f"{field} supera el máximo permitido ({maximum}).")
    return float(v)


def validate_copy_trading(cfg):
    ct = cfg.get("copy_trading")
    if ct is None:
        return cfg
    if not isinstance(ct, dict):
        deny("blocked_allowlist", "copy_trading debe ser un objeto.")
    unknown = set(ct) - COPY_KEYS
    if unknown:
        deny("blocked_allowlist", "Campos no permitidos en copy_trading: " + ", ".join(sorted(map(str, unknown))))

    leader_org = ct.get("leader_organization_id")
    if leader_org is not None and (not isinstance(leader_org, str) or not ORG_RE.fullmatch(leader_org)):
        deny("blocked_allowlist", "copy_trading.leader_organization_id no válido.")
    leader_ag = ct.get("leader_agent_id")
    if not valid_agent(leader_ag):
        deny("blocked_allowlist", "copy_trading.leader_agent_id debe ser un identificador ag_... válido.")

    strategies = ct.get("strategies", {})
    if not isinstance(strategies, dict) or len(strategies) > 50:
        deny("blocked_allowlist", "copy_trading.strategies debe ser un objeto con hasta 50 estrategias.")

    known_services = set(configured_services(cfg))
    for strat_key, scfg in strategies.items():
        if not isinstance(strat_key, str) or not re.fullmatch(r"servicio_[a-z0-9_]{1,31}", strat_key):
            deny("blocked_allowlist", f"Nombre de estrategia no válido: {strat_key!r}.")
        if not isinstance(scfg, dict):
            deny("blocked_allowlist", f"copy_trading.strategies.{strat_key} debe ser un objeto.")
        if set(scfg) - STRATEGY_KEYS:
            deny("blocked_allowlist", f"Campos no permitidos en copy_trading.strategies.{strat_key}.")
        check_guards(scfg, strat_key)
        if strat_key == scfg.get("target_service"):
            deny("blocked_allowlist", f"{strat_key}: la estrategia y target_service deben ser distintos.")
        if "enabled" in scfg and type(scfg["enabled"]) is not bool:
            deny("blocked_allowlist", f"{strat_key}.enabled debe ser booleano.")
        target = scfg.get("target_service")
        if not isinstance(target, str) or target not in known_services:
            deny("blocked_allowlist", f"{strat_key}.target_service no es un servicio configurado.")
        mode = scfg.get("sizing_mode", "risk_pct")
        if mode not in SIZING_MODES:
            deny("blocked_risk", f"{strat_key}.sizing_mode debe ser 'risk_pct', 'equity_pct' o 'mirror_leader'.")
        check_history(scfg, strat_key)
        for k in ("attest_key", "stats_key"):
            if scfg.get(k) is not None:
                check_side_key(cfg, scfg[k], f"{strat_key}.{k}")
        if scfg.get("attest_key") and scfg.get("attest_key") == scfg.get("stats_key"):
            deny("blocked_allowlist", f"{strat_key}: attest_key y stats_key deben ser distintas.")
        for k in ("public_confirm", "public_confirm_testnet"):
            if k in scfg and type(scfg[k]) is not bool:
                deny("blocked_allowlist", f"{strat_key}.{k} debe ser booleano.")
        if scfg.get("public_stats_log") is not None:
            from .public_stats import check_log_id
            check_log_id(scfg["public_stats_log"], f"{strat_key}.public_stats_log")
        elif scfg.get("public_confirm"):
            deny("blocked_allowlist", f"{strat_key}.public_confirm requiere public_stats_log.")
        if "risk_pct" in scfg and scfg["risk_pct"] is not None:
            _check_pos(scfg["risk_pct"], f"{strat_key}.risk_pct", maximum=25.0)
        if "max_risk_pct" in scfg and scfg["max_risk_pct"] is not None:
            _check_pos(scfg["max_risk_pct"], f"{strat_key}.max_risk_pct", maximum=25.0)
        if "equity_pct" in scfg and scfg["equity_pct"] is not None:
            _check_pos(scfg["equity_pct"], f"{strat_key}.equity_pct", maximum=100.0)
        if "max_equity_pct" in scfg and scfg["max_equity_pct"] is not None:
            _check_pos(scfg["max_equity_pct"], f"{strat_key}.max_equity_pct", maximum=100.0)
        if "max_notional_usdt" in scfg and scfg["max_notional_usdt"] is not None:
            _check_pos(scfg["max_notional_usdt"], f"{strat_key}.max_notional_usdt")
        if "max_leverage" in scfg and scfg["max_leverage"] is not None:
            lev = scfg["max_leverage"]
            if type(lev) is not int or not 1 <= lev <= 125:
                deny("blocked_risk", f"{strat_key}.max_leverage debe ser un entero entre 1 y 125.")
        if "allowed_symbols" in scfg and scfg["allowed_symbols"] is not None:
            syms = scfg["allowed_symbols"]
            if (not isinstance(syms, list) or len(syms) > 50
                    or any(not isinstance(s, str) or not SYMBOL_RE.fullmatch(s) for s in syms)):
                deny("blocked_risk", f"{strat_key}.allowed_symbols no válido.")
        if "allowed_sides" in scfg and scfg["allowed_sides"] is not None:
            sides = scfg["allowed_sides"]
            if not isinstance(sides, list) or not sides or any(s not in SIDES for s in sides):
                deny("blocked_risk", f"{strat_key}.allowed_sides no válido.")
        rep = scfg.get("status_reporting", "none")
        if rep not in REPORTING_MODES:
            deny("blocked_allowlist", f"{strat_key}.status_reporting debe ser none, anonymized o leader_visible.")
    return cfg


def check_history(c, where):
    n = c.get("history_slots", DEFAULT_HISTORY)
    if type(n) is not int or not 0 <= n <= 8:
        deny("blocked_allowlist", f"{where}.history_slots debe ser un entero entre 0 y 8.")
    return n


def check_side_key(cfg, key, where):
    """A HEL key used only for statistics or attestations, never for orders."""
    if not isinstance(key, str) or not re.fullmatch(r"servicio_[a-z0-9_]{1,31}", key):
        deny("blocked_allowlist", f"{where} debe ser una clave servicio_...")
    from .security import strategy_keys
    if key in strategy_keys(cfg) or key in (cfg.get("service_adapters") or {}) or key in (cfg.get("services") or []):
        deny("blocked_allowlist", f"{where} no puede ser un servicio ni una estrategia.")
    return key


def follower_alias(agent_id, strategy_service):
    digest = hashlib.sha256(f"{agent_id}:{strategy_service}".encode("utf-8")).hexdigest()
    return "flw_" + digest[:12]


class FollowerCopyRunner:
    """Runs on the FOLLOWER's own computer with the follower's own exchange keys."""

    def __init__(self, cfg, source, ledger, adapters, env=None, live=False, stop_file=None,
                 reporter=None, clock=time.time):
        from .security import validate_config
        self.cfg = validate_config(cfg)
        self.source = source
        self.ledger = ledger
        self.adapters = adapters
        self.env = {} if env is None else env
        self.live = live
        self.stop_file = stop_file
        self.reporter = reporter  # Optional callable(report_dict) -> posts status back to HEL
        self.clock = clock

    def _emit_report(self, strategy_service, scfg, master_req, decision, reason=None):
        mode = scfg.get("status_reporting", "none")
        if mode == "none" or self.reporter is None:
            return None
        agent_id = self.cfg.get("agent_id", "")
        payload = {
            "strategy": strategy_service,
            "request_id": master_req,
            "decision": decision,
            "visibility": mode,
            "follower": follower_alias(agent_id, strategy_service) if mode == "anonymized" else agent_id,
            "at": int(self.clock()),
        }
        if reason:
            payload["reason"] = str(reason)[:160]
        # Never include keys, equity, or exact quantities in status reports!
        self.reporter(payload)
        return payload

    def sync_strategy(self, strategy_service):
        ct = self.cfg.get("copy_trading") or {}
        strategies = ct.get("strategies") or {}
        scfg = strategies.get(strategy_service)
        if not isinstance(scfg, dict):
            deny("blocked_allowlist", f"Estrategia no suscrita localmente: {strategy_service}.")

        target_service = scfg["target_service"]

        with self.ledger.lock():
            try:
                if scfg.get("enabled", True) is not True:
                    return self.ledger.audit("skipped_paused", service=target_service,
                                             strategy=strategy_service, reason="Estrategia pausada por el seguidor.")
                if self.stop_file:
                    import os
                    if os.path.exists(self.stop_file):
                        deny("blocked_kill_switch", "Existe el archivo local de parada de emergencia.")
                if self.live:
                    require_live(self.env, self.live, self.stop_file)

                state = self.source.read(strategy_service)
                if scfg.get("stats_key"):
                    from .stats import watch_head
                    watch_head(self.ledger, self.source, strategy_service, scfg["stats_key"],
                               (self.cfg.get("copy_trading") or {}).get("leader_agent_id"), self.clock())
                for old in R.missed_events(self.source, self.ledger, strategy_service, state,
                                           scfg.get("history_slots", DEFAULT_HISTORY), adaptive=True):
                    done = self._process(strategy_service, scfg, old)
                    if done["decision"] in R.RETRY:
                        return done
                out = self._process(strategy_service, scfg, state)
                if scfg.get("public_stats_log") and self.live and out.get("decision") not in R.RETRY:
                    from . import public_stats as PS
                    PS.watch(self.ledger, self.source, strategy_service, scfg["public_stats_log"],
                             ct.get("leader_agent_id"), self.clock())
                    PS.confirm_closed(self.cfg, self.ledger, self.source, strategy_service, scfg, self.clock(), self.env)
                return out
            except (PolicyBlocked, Blocked) as e:
                return self.ledger.audit(e.decision, service=target_service, strategy=strategy_service, reason=e.reason)
            except TransportError as e:
                return self.ledger.audit("blocked_source", service=target_service, strategy=strategy_service,
                                         reason=str(e))

    def _process(self, strategy_service, scfg, state):
        leader_id = (self.cfg.get("copy_trading") or {}).get("leader_agent_id")
        target_service = scfg["target_service"]
        revision = request_id = None
        actors = {}
        try:
            actors = audit_actors(state)
            checked = validate_outbox(self.cfg, strategy_service, state)
            if checked is None:
                return self.ledger.audit("skipped_empty", service=target_service, strategy=strategy_service)

            ob, record = checked["outbox"], checked["record"]
            revision, request_id = ob["revision"], ob["request_id"]

            # Idempotency per (strategy_service, master_request_id)
            existing = self.ledger.mirror_entry(strategy_service, request_id, "follower_self")
            if existing is not None:
                return self.ledger.audit("skipped_already_copied", service=target_service,
                                         strategy=strategy_service, revision=revision,
                                         request_id=request_id, **actors)

            # Verify master order was actually signed by the subscribed leader_agent_id
            adata = approval_data(state)
            signers = adata.get("approvals") or [
                a for a in (adata.get("proposed_by"), adata.get("confirmed_by")) if valid_agent(a)
            ]
            proposer = adata.get("proposed_by")
            if not leader_id or leader_id not in signers or (proposer and proposer != leader_id):
                raise PolicyBlocked(
                    "blocked_untrusted_leader",
                    f"untrusted_leader: La orden maestra no está firmada por el líder configurado ({leader_id}).",
                    "untrusted_leader",
                )
            R.check_gap(R.Store(self.ledger), self.ledger, strategy_service, ob)
            if scfg.get("stats_key") or scfg.get("attest_key") or scfg.get("public_stats_log"):
                from .stats import witness_event
                witness_event(self.ledger, strategy_service, request_id, record, state, self.clock())
            try:
                if ob.get("objective") != "crear":
                    deny("blocked_integrity", "Los eventos maestros deben publicarse con objective=crear.")
                R.remember_expiry(self.ledger, strategy_service, request_id, record, self.clock(), state)
                eng = R.follower_engine(self.cfg, self.ledger, self.adapters, strategy_service, self.clock, record)
                out = R.run_event(eng, self.cfg, strategy_service, request_id, record, leader_id, state=state)
            except Blocked as e:
                out = R.block(e)
            R.record(self.ledger, strategy_service, request_id, "follower_self", target_service, out, self.clock())
            report = None
            if out["decision"] not in R.RETRY:
                # Only the decision code leaves this computer; reasons can mention balances.
                report = self._emit_report(strategy_service, scfg, request_id, out["decision"])
            if scfg.get("attest_key"):
                self._attest(strategy_service, scfg)
            return R.log(self.ledger, out, target_service, ob, strategy=strategy_service,
                         action="copy_" + record["action"], report=report, **actors)

        except (PolicyBlocked, Blocked) as e:
            if request_id and e.decision not in R.RETRY:
                self.ledger.record_mirror(strategy_service, request_id, "follower_self",
                                          target_service, e.decision, None, None, e.reason, self.clock())
                self._emit_report(strategy_service, scfg, request_id, e.decision)
            return self.ledger.audit(e.decision, service=target_service, strategy=strategy_service,
                                     revision=revision, request_id=request_id, reason=e.reason, **actors)
        except TransportError as e:
            return self.ledger.audit("blocked_source", service=target_service, strategy=strategy_service,
                                     revision=revision, request_id=request_id, reason=str(e), **actors)

    def _attest(self, strategy, scfg):
        if not self.live:
            return
        from .stats import publish_attestation
        publish_attestation(self.ledger, self.source, strategy, scfg["attest_key"], self.clock())

    def stop(self, strategy_service, mode="new_entries"):
        """Manual stop: 'new_entries' keeps managing open trades; 'close_all' also closes them."""
        with self.ledger.lock():
            if self.live and mode == "close_all":
                require_live(self.env, self.live, self.stop_file)
            return R.stop_copying(self.cfg, self.ledger, self.adapters, strategy_service, mode, self.clock)

    def resume(self, strategy_service):
        with self.ledger.lock():
            return R.resume_copying(self.cfg, self.ledger, strategy_service)

    def monitor(self):
        """Reconcile open copied trades: fills, take profits, auto-breakeven and lost stops."""
        with self.ledger.lock():
            if self.live:
                require_live(self.env, self.live, self.stop_file)
            out = R.monitor_all(self.cfg, self.ledger, self.adapters, self.clock)
            if out:
                attest_all(self.cfg, self.ledger, self.source, self.live, self.clock, self.env)
            return out


def attest_all(cfg, ledger, source, live, clock=time.time, env=None):
    if not live:
        return
    for s, c in R.copy_strategies(cfg).items():
        if c.get("attest_key"):
            from .stats import publish_attestation
            publish_attestation(ledger, source, s, c["attest_key"], clock())
        if c.get("public_confirm"):
            from .public_stats import confirm_closed
            confirm_closed(cfg, ledger, source, s, c, clock(), env)
