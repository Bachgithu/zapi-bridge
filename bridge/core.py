import os
import time

from .adapters import DryRunAdapter
from .security import Blocked, deny, require_live, validate_config, validate_outbox, check_service, adapter_kind
from .transport import TransportError
import json
from .policy import PolicyBlocked, audit_actors, check_policy
from .subaccounts import rate_limit_scope_for_service
from .mirror import enrolled_subaccounts, execute_mirror_fanout
from . import trade_router

class Bridge:
    def __init__(self, cfg, source, ledger, adapters, env=None, live=False, stop_file=None, clock=time.time):
        self.cfg = validate_config(cfg)
        self.source = source
        self.ledger = ledger
        self.adapters = adapters
        self.env = os.environ if env is None else env
        self.live = live
        self.stop_file = stop_file
        self.clock = clock
        expected_mode = "live" if live else "dry-run"
        if ledger.mode != expected_mode:
            deny("blocked_kill_switch", "El registro local no corresponde al modo de ejecución.")
        for service, adapter in adapters.items():
            check_service(cfg, service)
            if live and service == "servicio_telegram":
                from .telegram import TelegramAdapter
                if not isinstance(adapter, TelegramAdapter):
                    deny("blocked_allowlist", "Adaptador de Telegram no válido.")
                if adapter.cfg != cfg:
                    deny("blocked_allowlist", "El adaptador de Telegram usa otra configuración.")
                adapter.ledger = ledger
            if not live and not isinstance(adapter, DryRunAdapter):
                deny("blocked_kill_switch", "El modo de simulación solo admite adaptadores simulados.")
            if live and isinstance(adapter, DryRunAdapter):
                deny("blocked_kill_switch", "El modo real no admite adaptadores simulados.")

    def monitor(self):
        """Follow up managed trades (fills, auto-breakeven, cleanup). Runs even if hifas is unreachable."""
        with self.ledger.lock():
            if self.stop_file and os.path.exists(self.stop_file):
                return []
            if self.live:
                require_live(self.env, self.live, self.stop_file)
            out = trade_router.monitor_all(self.cfg, self.ledger, self.adapters, self.clock)
            if out:
                from .copy_trade import attest_all
                attest_all(self.cfg, self.ledger, self.source, self.live, self.clock, self.env)
            return out

    def sync(self, service):
        if service in trade_router.copy_strategies(self.cfg):
            from .copy_trade import FollowerCopyRunner
            return FollowerCopyRunner(self.cfg, self.source, self.ledger, self.adapters, env=self.env,
                                      live=self.live, stop_file=self.stop_file, clock=self.clock).sync_strategy(service)
        if service in ((self.cfg.get("leader") or {}).get("strategies") or {}) and not enrolled_subaccounts(self.cfg, service):
            return self.ledger.audit("skipped_leader_stream", service=service,
                                     reason="Estrategia publicada por este puente como líder.")
        enrolled = enrolled_subaccounts(self.cfg, service)
        if enrolled and not (self.stop_file and os.path.exists(self.stop_file)):
            from .copy_trade import DEFAULT_HISTORY
            slots = max(m.get("history_slots", DEFAULT_HISTORY) for _, _, m in enrolled)
            try:
                if self.live:
                    require_live(self.env, self.live, self.stop_file)
                state = self.source.read(service)
                for old in trade_router.missed_events(self.source, self.ledger, service, state, slots, adaptive=True):
                    done = self._sync(service, old)
                    if done.get("decision") in trade_router.RETRY or any(
                            r.get("decision") in trade_router.RETRY for r in done.get("results") or []):
                        return done
                return self._sync(service, state)
            except (Blocked, TransportError):
                pass  # the normal path below reports it
        return self._sync(service)

    def _sync(self, service, preloaded=None):
        revision = request_id = None
        actors = {}
        with self.ledger.lock():
            self.ledger.audit("poll", service=service)
            try:
                check_service(self.cfg, service)
                if self.stop_file and os.path.exists(self.stop_file):
                    deny("blocked_kill_switch", "Existe el archivo local de parada de emergencia.")
                if self.live:
                    require_live(self.env, self.live, self.stop_file)

                state = preloaded if preloaded is not None else self.source.read(service)
                if isinstance(state, dict) and isinstance(state.get("outbox"), dict):
                    revision = state["outbox"].get("revision")
                    request_id = state["outbox"].get("request_id")
                actors = audit_actors(state)
                checked = validate_outbox(self.cfg, service, state)
                if checked is None:
                    return self.ledger.audit("skipped_empty", service=service)

                ob, record = checked["outbox"], checked["record"]
                revision, request_id = ob["revision"], ob["request_id"]

                if self.ledger.pending(service):
                    deny("blocked_uncertain", "Hay una escritura anterior con resultado incierto; requiere revisión manual.")

                existing = self.ledger.entry(service, revision, request_id)
                if existing is not None:
                    return self.ledger.audit("skipped_already_synced", service=service,
                                             revision=revision, request_id=request_id, **actors)

                resource = self.ledger.resource(service)
                last = 0 if resource is None else resource["revision"]
                managed = (ob["present"] and trade_router.is_managed(self.cfg, service, ob["record"])) \
                    or trade_router.is_stream(self.cfg, service)
                if revision <= last and not managed:
                    deny("blocked_replay", "La revisión ya fue sincronizada o es anterior.")
                parsed_order = None
                if managed:
                    # The engine checks caps and trader scope against the real size and position side.
                    parsed_order = {k: record[k] for k in ("symbol", "side", "leverage") if k in record} \
                        if record and record["action"] == "open" else None
                elif isinstance(record, str) and record.lstrip().startswith("{"):
                    try:
                        parsed_order = json.loads(record)
                    except ValueError:
                        parsed_order = None
                try:
                    check_policy(self.cfg, service, state, order=parsed_order)
                    if not managed:
                        from .policy import approval_data
                        from .subaccounts import check_classic_trader_event
                        check_classic_trader_event(self.cfg, service, approval_data(state), ob, record)
                except PolicyBlocked:
                    self.ledger.record_policy_block(service, revision, request_id)
                    raise
                if enrolled_subaccounts(self.cfg, service):
                    return execute_mirror_fanout(
                        self.cfg, self.ledger, self.adapters,
                        service, state, ob, record, self.clock,
                    )
                if managed:
                    if not enrolled_subaccounts(self.cfg, service) and trade_router.is_stream(self.cfg, service):
                        return self.ledger.audit("skipped_paused", service=service, revision=revision,
                                                 request_id=request_id, reason="Ninguna subcuenta activa sigue esta estrategia.")
                    if ob["objective"] == "deshacer":
                        deny("blocked_risk", "Las operaciones gestionadas no se deshacen; envía un evento nuevo.")
                    return trade_router.sync_direct(self, service, state, ob, record)
                recovered = False
                if ob["previous_revision"] != last:
                    if not self.ledger.only_policy_blocks(service, last, revision):
                        deny("blocked_gap", "Faltan revisiones intermedias; no se sincroniza automáticamente.")
                    recovered = True
                if self.ledger.request_used(service, request_id):
                    deny("blocked_replay", "request_id ya utilizado en este servicio.")

                rl_scope, rl_min, rl_hr = rate_limit_scope_for_service(self.cfg, service)
                action = ob["action_applied"]
                kind = adapter_kind(self.cfg, service)
                original_objective = ob["objective"]
                if kind:
                    ob = dict(ob)
                    ob["proposed_by"] = actors.get("proposed_by")
                    ob["confirmed_by"] = actors.get("confirmed_by")
                active = bool(resource is not None and resource["active"])
                external_id = None if resource is None else resource["external_id"]
                if recovered:
                    # Las revisiones intermedias fueron bloqueadas localmente y nunca se ejecutaron.
                    ob = dict(ob)
                    ob["previous_revision"] = last
                    action = ("actualizar" if active else "crear") if ob["present"] else "eliminar"
                    ob["action_applied"] = action
                    if ob["objective"] != "deshacer":
                        ob["objective"] = action
                    if service == "servicio_telegram" and active:
                        message = self.ledger.telegram_message(service)
                        if message is not None:
                            title, _, detail = message["text"].partition("\n\n")
                        ob["previous_record"] = json.dumps(
                                {"title": title, "detail": detail, "meta": "anterior"},
                                ensure_ascii=False, separators=(",", ":"))
                    if kind in ("binance_spot", "binance_futures", "kraken_spot", "kraken_futures", "bybit_spot", "bybit_futures", "kucoin_spot", "kucoin_futures", "coinbase_spot"):
                        # Una orden bloqueada no debe convertir otra intención en una orden nueva.
                        ob["objective"] = original_objective
                        if original_objective == "crear" and active:
                            deny("blocked_integrity", "Ya existe una orden externa activa.")
                        if original_objective == "crear" and not active:
                            action = "crear"
                            ob["action_applied"] = action
                    if action == "eliminar" and not active:
                        # Ni el estado local ni el nuevo estado aprobado contienen un recurso.
                        self.ledger.begin(ob, self.clock(), scope=rl_scope)
                        self.ledger.finish(ob, external_id, False)
                        return self.ledger.audit("applied", service=service, revision=revision,
                                                 request_id=request_id, action=action, **actors)
                if action == "crear" and active:
                    deny("blocked_integrity", "Ya existe un recurso externo activo.")
                if action in ("actualizar", "eliminar") and not active:
                    deny("blocked_integrity", "No existe un recurso externo activo.")

                self.ledger.check_rate(self.cfg, self.clock(), scope=rl_scope, max_per_minute=rl_min, max_per_hour=rl_hr)
                adapter = self.adapters.get(service)
                if adapter is None:
                    deny("blocked_allowlist", "No hay adaptador para el servicio.")

                if self.live:
                    require_live(self.env, self.live, self.stop_file)

                if kind:
                    preflight = getattr(adapter, "preflight_order", None)
                    if preflight is not None:
                        preflight(action, external_id, record, ob, state)
                    else:
                        deny("blocked_allowlist", "Adaptador no válido para el servicio.")

                self.ledger.begin(ob, self.clock())
                try:
                    if action == "crear":
                        if ob["objective"] == "deshacer" and external_id:
                            external_id = adapter.restore(external_id, record, ob)
                        else:
                            external_id = adapter.create(record, ob)
                        active = True
                    elif action == "actualizar":
                        external_id = adapter.update(external_id, record, ob)
                        active = True
                    elif action == "eliminar":
                        adapter.delete(external_id, ob)
                        active = False
                    else:
                        deny("blocked_integrity", "Acción no permitida.")
                except (Blocked, TransportError) as e:
                    # La entrada permanece pendiente: no se reintenta automáticamente
                    # porque el servicio externo pudo haber aplicado el cambio.
                    if isinstance(e, Blocked):
                        raise
                    deny("blocked_uncertain", f"Falló la escritura externa; resultado incierto. {str(e)}")

                self.ledger.finish(ob, external_id, active)
                message = getattr(adapter, "message", None) if kind else None
                return self.ledger.audit("applied", service=service, revision=revision,
                                         request_id=request_id, action=action,
                                         external_id=None if external_id is None else str(external_id),
                                         reason=message, **actors)
            except PolicyBlocked as e:
                return self.ledger.audit(e.decision, service=service, revision=revision,
                                         request_id=request_id, reason=e.reason,
                                         reason_code=e.code, **actors)
            except Blocked as e:
                return self.ledger.audit(e.decision, service=service, revision=revision,
                                         request_id=request_id, reason=e.reason, **actors)
            except TransportError as e:
                return self.ledger.audit("blocked_source", service=service, revision=revision,
                                         request_id=request_id, reason=str(e), **actors)

    def baseline(self, service):
        """Registra explícitamente un estado vacío como punto de partida, sin escribir fuera."""
        with self.ledger.lock():
            self.ledger.audit("baseline_poll", service=service)
            try:
                check_service(self.cfg, service)
                if self.stop_file and os.path.exists(self.stop_file):
                    deny("blocked_kill_switch", "Existe el archivo local de parada de emergencia.")
                if self.live:
                    require_live(self.env, self.live, self.stop_file)
                state = self.source.read(service)
                checked = validate_outbox(self.cfg, service, state)
                if checked is None:
                    return self.ledger.audit("skipped_empty", service=service)
                ob = checked["outbox"]
                if ob["present"] or ob["action_applied"] != "eliminar":
                    deny("blocked_integrity", "El punto de partida requiere que el registro actual esté eliminado.")
                existing = self.ledger.db.execute(
                    "SELECT 1 FROM entries WHERE service=? LIMIT 1", (service,)).fetchone()
                if self.ledger.resource(service) is not None or existing is not None:
                    deny("blocked_replay", "El servicio ya tiene un registro local; no se cambia su punto de partida.")
                with self.ledger.db:
                    self.ledger.db.execute(
                        "INSERT INTO entries(service,revision,request_id,status,action,created) VALUES(?,?,?,?,?,?)",
                        (service, ob["revision"], ob["request_id"], "baseline", "baseline", self.clock()))
                    self.ledger.db.execute(
                        "INSERT INTO resources(service,external_id,active,revision) VALUES(?,?,?,?)",
                        (service, None, 0, ob["revision"]))
                return self.ledger.audit("baseline_recorded", service=service,
                                         revision=ob["revision"], request_id=ob["request_id"],
                                         **audit_actors(state))
            except Blocked as e:
                return self.ledger.audit(e.decision, service=service, reason=e.reason)
            except TransportError as e:
                return self.ledger.audit("blocked_source", service=service, reason=str(e))
