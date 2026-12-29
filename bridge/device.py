"""Device binding for hifas follower tokens.

The private Ed25519 key stays in runtime/device.seed (mode 600) and is never printed.
Only the public key and per-request signatures leave this machine.
"""
import hashlib
import os
import re
import secrets
import stat
import time
from pathlib import Path

from . import ed25519
from .security import deny

BASE = "https://hifas.app"
SEED_FILE = "device.seed"
REQ_RE = re.compile(r"frq_[a-f0-9]{16}")
READER_RE = re.compile(r"hbr_[A-Za-z0-9_-]{43}")
LINK = "python3 zapi_bridge.py device link <frq_id>"

# Fixed local messages, chosen by hifas error code. Response text is never shown.
ERRORS = {
    "device_signature_required": "Este token de seguidor solo funciona en el dispositivo donde se vinculó. Vincúlalo aquí con: " + LINK,
    "device_required": "Este token no está vinculado a un dispositivo. Obtén uno nuevo con: " + LINK,
    "device_signature_invalid": "La firma de este dispositivo no corresponde al token. Si moviste el puente, vuelve a vincularlo con: " + LINK + " --replace",
    "device_timestamp_expired": "La hora de este equipo difiere más de 60 s de la de hifas. Sincroniza el reloj (NTP)",
    "device_nonce_replayed": "hifas rechazó una petición firmada repetida. Inténtalo de nuevo",
    "follow_suspended": "hifas suspendió este seguimiento por un acceso desde un país restringido o posible uso compartido del token. El administrador de la organización lo revisará",
    "device_mismatch": "Este seguimiento ya está vinculado a otro dispositivo. Para reemplazarlo repite con --replace (revoca el anterior y cuenta para el límite de cambios)",
    "device_rotation_limit": "Se alcanzó el límite de cambios de dispositivo de los últimos 30 días",
    "follow_request_not_found": "No existe ese seguimiento para esta clave de agente",
    "followable_closed": "La estrategia está cerrada",
    "no_public_log_linked": "La estrategia no tiene un registro público vinculado",
    "attestation_required": "El agente debe aceptar los términos de copy trading en hifas",
    "attestation_outdated": "Los términos de copy trading cambiaron; el agente debe aceptarlos de nuevo en hifas",
    "subscription_payment_required": "Falta pagar la suscripción de esta estrategia en hifas",
    "subscription_expired": "La suscripción de esta estrategia venció",
    "bridge_access_denied": "Este seguimiento no está aprobado o ya no está activo",
}


def _read(path):
    if path.is_symlink():
        deny("blocked_credentials", "La clave del dispositivo no puede ser un enlace simbólico.")
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    except OSError:
        deny("blocked_credentials", "No se pudo leer la clave del dispositivo.")
    if not stat.S_ISREG(st.st_mode):
        deny("blocked_credentials", "La clave del dispositivo no es un archivo regular.")
    try:
        if os.name != "nt" and st.st_mode & 0o077:
            os.chmod(path, 0o600)
        raw = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        deny("blocked_credentials", "No se pudo leer la clave del dispositivo.")
    if not re.fullmatch(r"[a-f0-9]{64}", raw):
        deny("blocked_credentials", "La clave del dispositivo en runtime/" + SEED_FILE + " está dañada.")
    return bytes.fromhex(raw)


class Device:
    def __init__(self, seed):
        self._seed = seed
        self.public_key = ed25519.public_key(seed).hex()

    def __repr__(self):
        return "<Device " + self.public_key[:12] + ">"

    @classmethod
    def load(cls, runtime, create=False):
        path = Path(runtime) / SEED_FILE
        seed = _read(path)
        if seed is None:
            if not create:
                return None
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            seed = secrets.token_bytes(32)
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                return cls(_read(path))
            with os.fdopen(fd, "w") as f:
                f.write(seed.hex())
        return cls(seed)

    def headers(self, token, method, path, data=b"", now=None, nonce=None):
        ts = str(int(time.time() if now is None else now))
        nonce = nonce or secrets.token_hex(16)
        msg = "\n".join(("hifas-device-v1", ts, nonce, method.upper(), path,
                         hashlib.sha256(data or b"").hexdigest(), hashlib.sha256(token.encode()).hexdigest()))
        return {"X-Device-Timestamp": ts, "X-Device-Nonce": nonce,
                "X-Device-Signature": ed25519.sign(self._seed, msg.encode()).hex()}


def sign_request(runtime, method, url, headers, data):
    """Adds a device signature to hifas calls made with a follower token, when this bridge has a device key."""
    if runtime is None or not url.startswith(BASE + "/v1/"):
        return headers
    auth = headers.get("Authorization", "")
    if not auth.startswith(("Bearer hbr_", "Bearer hct_")):
        return headers
    dev = Device.load(runtime)
    if dev is None:
        return headers
    return {**headers, **dev.headers(auth[7:], method, url[len(BASE):], data)}


def show(app):
    return {"device_public_key": Device.load(app.runtime, create=True).public_key}


def link(app, request_id, agent_key, replace=False, confirm=False):
    """Binds this bridge to a follow and stores the issued tokens in .env. The agent key is used once and not kept."""
    from .app import SECRETS
    from .hifas import CONFIRM_ENV, CONFIRM_RE, READER_ENV, load_confirm_tokens, unwrap
    from .transport import TransportError
    if not isinstance(request_id, str) or not REQ_RE.fullmatch(request_id):
        deny("blocked_allowlist", "Indica el identificador del seguimiento (frq_...).")
    agent_key = (agent_key or "").strip()
    if not re.fullmatch(r"msl_[A-Za-z0-9_-]{16,96}", agent_key):
        deny("blocked_credentials", "Se necesita la clave del agente de hifas (msl_...).")

    def post(kind, body):
        try:
            out = unwrap(app.transport.request("POST", BASE + "/v1/follow-requests/" + request_id + "/" + kind,
                                               headers={"Authorization": "Bearer " + agent_key}, body=body))
        except TransportError as e:
            if e.status == 401:
                deny("blocked_credentials", "hifas rechazó la clave del agente.")
            deny("blocked_device", str(e))
        if not isinstance(out, dict) or (out.get("device") or {}).get("public_key") != dev.public_key:
            deny("blocked_integrity", "hifas no confirmó la vinculación de este dispositivo.")
        return out

    with app.mutex, app.cycle_lock():
        env = app.read_local_env()
        dev = Device.load(app.runtime, create=True)
        out = post("reader-token", {"device_public_key": dev.public_key, **({"replace_device": True} if replace else {})})
        token = out.get("token")
        if not isinstance(token, str) or not READER_RE.fullmatch(token):
            deny("blocked_integrity", "hifas no devolvió un token de lectura válido.")
        app._pause()
        env.pop(SECRETS["hifas"], None)
        env[READER_ENV] = token
        env["BRIDGE_ENABLED"] = "false"
        app.write_local_env(env)
        result = {"linked": True, "request_id": request_id, "device_public_key": dev.public_key,
                  "replaced": bool(out.get("device_replaced")), "rotations_left": out["device"].get("rotations_left"),
                  "reader_token": "guardado en .env", "confirm_token": None, "active": False}
        if confirm:
            try:
                c = post("confirm-token", {"device_public_key": dev.public_key}).get("token")
                m = CONFIRM_RE.fullmatch(c) if isinstance(c, str) else None
                if not m:
                    deny("blocked_integrity", "hifas no devolvió un token de confirmación válido.")
                tokens = load_confirm_tokens(env)
                tokens["plog_" + m.group(1)] = c
                env[CONFIRM_ENV] = ",".join(tokens.values())
                app.write_local_env(env)
                result["confirm_token"] = "guardado en .env"
            except Exception as e:
                result["confirm_token_error"] = getattr(e, "reason", "No se pudo obtener el token de confirmación.")
        return result
