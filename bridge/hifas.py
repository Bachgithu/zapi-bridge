import os
import re
import stat
from pathlib import Path

from .security import check_identity, check_pin, check_service, deny
from .policy import attach_approval

BASE = "https://hifas.app"

def unwrap(o):
    if isinstance(o, dict):
        if "untrusted_data" in o and set(o) <= {"untrusted_data", "flagged", "note"}:
            return unwrap(o["untrusted_data"])
        return {k: unwrap(v) for k, v in o.items()}
    if isinstance(o, list):
        return [unwrap(x) for x in o]
    return o

READER_ENV = "HIFAS_BRIDGE_READER_TOKEN"
CONFIRM_ENV = "HIFAS_BRIDGE_CONFIRM_TOKEN"
CONFIRM_RE = re.compile(r"hct_([a-f0-9]{14})_[A-Za-z0-9_-]{43}")


def load_confirm_tokens(env=None):
    """Confirm-only tokens by public log id. Error messages never echo the value."""
    raw = ((env or {}).get(CONFIRM_ENV) or "").strip()
    if not raw:
        return {}
    out = {}
    for part in raw.split(","):
        token = part.strip()
        m = CONFIRM_RE.fullmatch(token)
        if not m:
            deny("blocked_credentials", CONFIRM_ENV + " debe contener tokens de confirmación hct_ separados por comas.")
        log_id = "plog_" + m.group(1)
        if log_id in out:
            deny("blocked_credentials", CONFIRM_ENV + " contiene dos tokens para el mismo registro.")
        out[log_id] = token
    return out

def load_agent_key(env=None):
    env = os.environ if env is None else env
    reader = env.get(READER_ENV)
    if reader:
        if env.get("HIFAS_BRIDGE_AGENT_KEY") or env.get("HIFAS_BRIDGE_AGENT_KEY_FILE"):
            deny("blocked_credentials", "Configura una sola credencial de hifas para el puente.")
        reader = reader.strip()
        if not reader.startswith("hbr_"):
            deny("blocked_credentials", "HIFAS_BRIDGE_READER_TOKEN debe contener un token de lectura hbr_.")
        return reader
    direct = env.get("HIFAS_BRIDGE_AGENT_KEY")
    if direct and direct.strip().startswith("hct_"):
        deny("blocked_credentials", "El token hct_ va en " + CONFIRM_ENV + "; para leer usa un token hbr_.")
    path = env.get("HIFAS_BRIDGE_AGENT_KEY_FILE")
    if direct and path:
        deny("blocked_credentials", "Configura una sola fuente para la clave del agente.")
    if direct:
        return direct.strip()
    if path:
        p = Path(path)
        try:
            st = p.stat()
            if not stat.S_ISREG(st.st_mode):
                deny("blocked_credentials", "El archivo de clave no es un archivo regular.")
            if st.st_mode & 0o077:
                deny("blocked_credentials", "El archivo de clave debe ser accesible solo por su propietario.")
            key = p.read_text().strip()
        except OSError:
            deny("blocked_credentials", "No se pudo leer el archivo de clave del agente.")
        if key:
            return key
    deny("blocked_credentials", "Falta HIFAS_BRIDGE_AGENT_KEY o HIFAS_BRIDGE_AGENT_KEY_FILE.")

def out_v5(spec):
    return spec.get("semantic_version") == "5.0.0"

class HifasSource:
    def __init__(self, cfg, key, transport):
        self.cfg = cfg
        self._key = key
        self.transport = transport

    def _is_reader(self):
        return isinstance(self._key, str) and self._key.startswith("hbr_")

    def _call(self, method, path, body=None):
        if self._is_reader() and (method != "GET" or not (path == "/v1/bridge/read" or path.startswith("/v1/bridge/read?"))):
            deny("blocked_credentials", "El token de lectura solo permite consultar el estado del puente.")
        return unwrap(self.transport.request(
            method, BASE + path,
            headers={"Authorization": "Bearer " + self._key},
            body=body))

    def _read_bridge(self, service=None, side=False):
        org = self.cfg.get("organization_id")
        if not org:
            deny("blocked_allowlist", "El token de lectura requiere una organización fijada.")
        if "allowed_organizations" in self.cfg and org not in self.cfg["allowed_organizations"]:
            deny("blocked_allowlist", "La organización no está en la lista local de organizaciones permitidas.")
        path = "/v1/bridge/read"
        if service is not None:
            if not side:
                check_service(self.cfg, service)
            path += "?service=" + service
        data = self._call("GET", path)
        if not isinstance(data, dict):
            deny("blocked_integrity", "hifas no devolvió una lectura válida.")
        if data.get("organization_id") != org:
            deny("blocked_allowlist", "La respuesta de HEL no corresponde a la organización fijada.")
        check_pin(self.cfg, data.get("place_id"), data)
        fee = data.get("fee_esporas")
        if data.get("read_only") is not True or type(fee) not in (int, float) or fee != 0:
            deny("blocked_integrity", "La lectura no fue gratuita y de solo lectura.")
        if not isinstance(data.get("state"), dict):
            deny("blocked_integrity", "hifas no devolvió un estado válido.")
        return data

    def verify(self):
        if self._is_reader():
            self._read_bridge()
            return False
        identity = self._call("GET", "/v1/me")
        check_identity(self.cfg, identity.get("agent") if isinstance(identity, dict) else None)
        place = self.cfg["place_id"]
        data = self._call("GET", f"/v1/places/{place}/mechanism")
        mechanism = data.get("mechanism", {}) if isinstance(data, dict) else {}
        if mechanism.get("type") != "hel":
            deny("blocked_allowlist", "El lugar no contiene una herramienta HEL.")
        if mechanism.get("fee_esporas") != 0:
            deny("blocked_allowlist", "La herramienta cobra esporas; el puente solo usa herramientas gratuitas.")
        spec = mechanism.get("spec")
        check_pin(self.cfg, mechanism.get("place_id"), spec)

        operations = spec.get("operations")
        permissions = spec.get("permissions") or []
        org = self.cfg.get("organization_id")
        if org is None:
            if any(p in ("hel.org_state.read", "hel.org_state.write") for p in permissions):
                deny("blocked_allowlist", "La herramienta usa estado organizacional y el puente no tiene una organización fijada.")
            if isinstance(operations, list) and any(
                isinstance(op, dict) and str(op.get("op", "")).startswith("org_state_") for op in operations
            ):
                deny("blocked_allowlist", "La herramienta usa estado organizacional y el puente no tiene una organización fijada.")
            return False

        if not isinstance(operations, list):
            deny("blocked_allowlist", "No se pudo verificar la definición organizacional de la herramienta.")
        if set(permissions) not in ({"hel.call", "hel.org_state.read", "hel.org_state.write"}, {"hel.org_state.read", "hel.org_state.write"}):
            deny("blocked_allowlist", "Los permisos de la herramienta organizacional no son los esperados.")

        inputs = spec.get("inputs") or {}
        uses_input = "org" in inputs
        found = 0
        for op in operations:
            if not isinstance(op, dict):
                deny("blocked_allowlist", "Operación HEL no válida.")
            kind = str(op.get("op", ""))
            if kind.startswith("state_"):
                deny("blocked_allowlist", "La herramienta organizacional contiene estado personal.")
            if kind.startswith("org_state_"):
                found += 1
                expected = {"input": "org"} if uses_input else org
                if op.get("org") != expected:
                    deny("blocked_allowlist", "La herramienta apunta a otra organización.")
        if not found:
            deny("blocked_allowlist", "La herramienta no usa estado organizacional.")

        organization = self._call("GET", f"/v1/organizations/{org}")
        organization = organization.get("organization", organization) if isinstance(organization, dict) else {}
        if organization.get("id") != org or organization.get("status") != "active":
            deny("blocked_allowlist", "La organización no coincide o no está activa.")
        membership = organization.get("viewer_membership")
        if not isinstance(membership, dict) or membership.get("status") != "active":
            deny("blocked_allowlist", "El agente no es miembro activo de la organización fijada.")
        self._has_slot = isinstance(inputs, dict) and "slot" in inputs and out_v5(spec)
        return uses_input

    def can_write(self):
        return not self._is_reader()

    def _verify_cached(self):
        import time
        hit = getattr(self, "_verified", None)
        if hit and time.time() - hit[0] < 300:
            return hit[1]
        uses = self.verify()
        self._verified = (time.time(), uses)
        return uses

    def _side_inputs(self, key):
        import re
        if not isinstance(key, str) or not re.fullmatch(r"servicio_[a-z0-9_]{1,31}", key):
            deny("blocked_allowlist", "Clave HEL no válida.")
        if not self.cfg.get("organization_id"):
            deny("blocked_allowlist", "Se requiere una organización fijada.")
        uses_input = self._verify_cached()
        if not getattr(self, "_has_slot", False):
            deny("blocked_allowlist", "Esta función requiere la herramienta HEL 5.0.0.")
        inputs = {"service": key, "slot": key}
        if uses_input:
            inputs["org"] = self.cfg["organization_id"]
        return inputs

    def _run(self, inputs, writes):
        data = self._call("POST", f"/v1/places/{self.cfg['place_id']}/use", {"action": "run", "input": inputs})
        if not isinstance(data, dict) or data.get("ok") is not True:
            deny("blocked_integrity", "hifas no confirmó la operación.")
        out = data.get("output")
        check_pin(self.cfg, data.get("place_id"), out)
        if data.get("fee_paid_esporas") != 0 or out.get("state_writes") != writes:
            deny("blocked_integrity", "Respuesta inesperada de hifas.")
        result = out.get("result")
        if (not isinstance(result, dict) or result.get("service") != inputs["service"]
                or result.get("organization_id") != self.cfg["organization_id"]):
            deny("blocked_integrity", "Resultado de HEL inesperado.")
        return out, result

    def read_key(self, key):
        """Read a side key (history, statistics, attestations)."""
        import re
        if self._is_reader():
            if not isinstance(key, str) or not re.fullmatch(r"servicio_[a-z0-9_]{1,31}", key):
                deny("blocked_allowlist", "Clave HEL no válida.")
            entry = self._read_bridge(key, side=True)["state"].get(key)
            return attach_approval(entry["value"], entry) if isinstance(entry, dict) and "value" in entry else None
        out, result = self._run({**self._side_inputs(key), "mode": "outbox"}, 0)
        return attach_approval(result.get("current_state"), out)

    def write_key(self, key, request_id, record, revision, slot=None):
        """Publish one record with mode=execute. Needs the agent's own key, never a reader token."""
        if self._is_reader():
            deny("blocked_credentials", "Publicar en hifas requiere la clave del agente; el token hbr_ es de solo lectura.")
        if not isinstance(record, str) or not 0 < len(record) <= 200:
            deny("blocked_sanitizer", "El registro para HEL debe tener entre 1 y 200 caracteres.")
        inputs = {**self._side_inputs(key), "mode": "execute", "objective": "crear", "record": record,
                  "request_id": request_id, "revision": int(revision)}
        if slot:
            inputs["slot"] = slot
        self._run(inputs, 1)

    def read(self, service):
        check_service(self.cfg, service)
        if self._is_reader():
            data = self._read_bridge(service)
            state = data["state"]
            if service not in state:
                return None
            entry = state[service]
            if not isinstance(entry, dict) or "value" not in entry:
                deny("blocked_integrity", "hifas no devolvió un estado válido.")
            return attach_approval(entry["value"], entry)
        uses_input = self.verify()
        place = self.cfg["place_id"]
        inputs = {"mode": "outbox", "service": service}
        if getattr(self, "_has_slot", False):
            inputs["slot"] = service  # keep the read inside this key's own ACL
        org = self.cfg.get("organization_id")
        if org is not None and uses_input:
            inputs["org"] = org
        data = self._call("POST", f"/v1/places/{place}/use", {
            "action": "run", "input": inputs
        })
        if not isinstance(data, dict) or data.get("ok") is not True:
            deny("blocked_integrity", "hifas no devolvió una lectura válida.")
        out = data.get("output")
        check_pin(self.cfg, data.get("place_id"), out)
        if data.get("fee_paid_esporas") != 0 or out.get("state_writes") != 0:
            deny("blocked_integrity", "La lectura no fue gratuita y de solo lectura.")
        result = out.get("result")
        if not isinstance(result, dict) or result.get("service") != service or result.get("version") not in ("4.1.0", "5.0.0"):
            deny("blocked_integrity", "Resultado de HEL inesperado.")
        if org is not None:
            if result.get("organization_id") != org or result.get("state_scope") != "organization":
                deny("blocked_allowlist", "La respuesta de HEL no corresponde a la organización fijada.")
        elif "organization_id" in result or result.get("state_scope") == "organization":
            deny("blocked_allowlist", "La respuesta de HEL es organizacional y el puente no tiene una organización fijada.")
        return attach_approval(result.get("current_state"), out)
