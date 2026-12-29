"""Runtime controls for copied strategies: the follower's manual stop and the leader's halt.

Both live in the local ledger, not in the configuration, so stopping one strategy never pauses
the rest of the bridge and survives restarts.
"""
import json

from .security import deny

STOP_MODES = ("new_entries", "close_all")


def _get(store, k):
    v = store.meta(k)
    return json.loads(v) if v else None


def _put(store, k, v):
    store.meta(k, json.dumps(v) if v is not None else "")


def stop_state(store, strategy, account):
    return _get(store, f"stop:{strategy}:{account}")


def set_stop(store, strategy, account, mode, now):
    if mode not in STOP_MODES:
        deny("blocked_allowlist", "Modo de parada no válido: usa new_entries o close_all.")
    prev = stop_state(store, strategy, account) or {}
    close_all = mode == "close_all" or prev.get("close_pending", False)
    st = {"mode": "close_all" if close_all else mode, "at": now, "close_pending": close_all,
          "attempt": prev.get("attempt", 0)}
    _put(store, f"stop:{strategy}:{account}", st)
    return st


def update_stop(store, strategy, account, st):
    _put(store, f"stop:{strategy}:{account}", st)


def clear_stop(store, strategy, account):
    st = stop_state(store, strategy, account)
    if st and st.get("close_pending"):
        deny("blocked_close_pending", "Todavía se están cerrando las posiciones copiadas; espera a que terminen.")
    _put(store, f"stop:{strategy}:{account}", None)


def halt_state(store, strategy, account, now):
    h = _get(store, f"halt:{strategy}:{account}")
    return h if h and now < h["until"] else None


def set_halt(store, strategy, account, until, reason):
    _put(store, f"halt:{strategy}:{account}", {"until": int(until), "reason": reason or "manual"})


def clear_halt(store, strategy, account):
    _put(store, f"halt:{strategy}:{account}", None)


def gate(store, strategy, account, action, now):
    """Refuse new exposure while stopped or halted. Exits and protective changes still pass."""
    if action not in ("open", "modify_entry"):
        return
    if stop_state(store, strategy, account):
        deny("skipped_copy_stopped", "Detuviste la copia de esta estrategia; no se abren entradas nuevas.")
    h = halt_state(store, strategy, account, now)
    if h:
        deny("skipped_leader_halted", f"El líder detuvo la estrategia ({h['reason']}) hasta {h['until']}.")
