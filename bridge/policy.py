import re

from .security import SERVICES, NEW_SERVICES, Blocked, deny, policy_custom_services

AGENT_RE = re.compile(r"ag_[a-f0-9]{16}")
POLICY_KEYS = {"allowed_agents", "require_dual_approval", "approver_agents"}

class PolicyBlocked(Blocked):
    def __init__(self, decision, reason, code):
        super().__init__(decision, reason)
        self.code = code

def valid_agent(value):
    return isinstance(value, str) and AGENT_RE.fullmatch(value) is not None

def validate_policies(policies, custom=()):
    if not isinstance(policies, dict):
        deny("blocked_allowlist", "service_policies debe ser un objeto por servicio.")
    for service, policy in policies.items():
        if (service not in SERVICES and service not in NEW_SERVICES and service not in custom) or not isinstance(policy, dict):
            deny("blocked_allowlist", "Política de servicio no válida.")
        unknown = set(policy) - POLICY_KEYS
        if unknown:
            deny("blocked_allowlist", "Campos de política no permitidos: " +
                 ", ".join(sorted(str(k)[:60] for k in unknown)))
        for key in ("allowed_agents", "approver_agents"):
            values = policy.get(key, [])
            if (not isinstance(values, list) or len(values) > 50
                    or any(not valid_agent(v) for v in values)):
                deny("blocked_allowlist", f"Lista no válida: {service}.{key}; usa identificadores ag_...")
        if type(policy.get("require_dual_approval", False)) is not bool:
            deny("blocked_allowlist", f"{service}.require_dual_approval debe ser verdadero o falso.")
    return policies

def normalize_policies(policies, custom=()):
    validate_policies(policies, custom)
    return {
        service: {
            "allowed_agents": list(dict.fromkeys(policy.get("allowed_agents", []))),
            "require_dual_approval": policy.get("require_dual_approval", False),
            "approver_agents": list(dict.fromkeys(policy.get("approver_agents", []))),
        }
        for service, policy in policies.items()
    }

class ApprovedState(dict):
    """Estado leído de hifas con la procedencia autenticada por el servidor."""
    approval = None
    published_at = None
    publication_error = False


def publication_time(value):
    """Server timestamp of the hifas state, as Unix seconds."""
    import math
    from datetime import datetime
    try:
        if type(value) in (int, float):
            ts = float(value)
        elif isinstance(value, str) and value:
            d = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
            if d.tzinfo is None:
                raise ValueError("timezone required")
            ts = d.timestamp()
        else:
            raise ValueError("no timestamp")
        if not math.isfinite(ts) or ts <= 0:
            raise ValueError("invalid timestamp")
        return ts
    except (ValueError, OverflowError, OSError):
        return None


def attach_approval(value, metadata):
    if not isinstance(value, dict):
        return value
    out = ApprovedState(value)
    approvals = metadata.get("approvals")
    if not isinstance(approvals, list):
        approvals = [a for a in (metadata.get("proposed_by"), metadata.get("confirmed_by")) if valid_agent(a)]
    out.approval = {
        "proposed_by": metadata.get("proposed_by"),
        "confirmed_by": metadata.get("confirmed_by"),
        "approvals": list(dict.fromkeys(a for a in approvals if valid_agent(a))),
    }
    if metadata.get("updated_at") is not None:
        out.published_at = publication_time(metadata["updated_at"])
        out.publication_error = out.published_at is None
    return out

def approval_data(state):
    if isinstance(state, ApprovedState):
        return dict(state.approval or {})
    if isinstance(state, dict):
        data = {k: state[k] for k in ("proposed_by", "confirmed_by", "approvals") if k in state}
        if "approvals" not in data:
            data["approvals"] = list(dict.fromkeys(
                a for a in (data.get("proposed_by"), data.get("confirmed_by")) if valid_agent(a)
            ))
        return data
    return {}

def audit_actors(state):
    data = approval_data(state)
    out = {k: data[k] for k in ("proposed_by", "confirmed_by") if valid_agent(data.get(k))}
    approvals = [a for a in (data.get("approvals") or []) if valid_agent(a)]
    if len(approvals) > 2:
        out["approvals"] = approvals
    return out

def check_policy(cfg, service, state, order=None):
    data = approval_data(state)
    # Per-subaccount defense-in-depth enforcement when service belongs to a configured subaccount.
    from .subaccounts import check_subaccount_policy
    if check_subaccount_policy(cfg, service, data, order=order):
        return

    policies = cfg.get("service_policies", {})
    validate_policies(policies, policy_custom_services(cfg))
    policy = policies.get(service, {})
    proposed, confirmed = data.get("proposed_by"), data.get("confirmed_by")
    allowed = policy.get("allowed_agents", [])
    if allowed:
        initiator = confirmed if proposed is None or proposed == "" else proposed
        if not valid_agent(initiator) or initiator not in allowed:
            raise PolicyBlocked(
                "blocked_agent_not_allowed",
                "agent_not_allowed: El agente que inició la orden no está en la lista de agentes permitidos de este servicio.",
                "agent_not_allowed")
    if policy.get("require_dual_approval", False):
        if not valid_agent(proposed) or not valid_agent(confirmed) or proposed == confirmed:
            raise PolicyBlocked(
                "blocked_dual_approval",
                "dual_approval_required: Requiere aprobación de un segundo agente.",
                "dual_approval_required")
        approvers = policy.get("approver_agents", [])
        if approvers and confirmed not in approvers:
            raise PolicyBlocked(
                "blocked_approver_not_allowed",
                "approver_not_allowed: El agente que confirmó la orden no está en la lista de agentes aprobadores de este servicio.",
                "approver_not_allowed")
