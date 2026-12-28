import os
import re

from .adapters import checked_record
from .security import (
    telegram_target,
    deny, require_live, sanitize_record, telegram_env_name, validate_config,
)
from .transport import TransportError

READ_METHODS = ("getMe", "getChat", "getChatMember")
WRITE_METHODS = ("sendMessage", "editMessageText", "deleteMessage")
TOKEN_RE = re.compile(r"[1-9][0-9]{4,19}:[A-Za-z0-9_-]{20,200}")


def telegram_text(record):
    return record["title"] + "\n\n" + record["detail"]


class TelegramAdapter:
    """Publica solo en el canal público fijado y modifica solo mensajes de su registro."""
    service = "servicio_telegram"

    def __init__(self, cfg, transport, env=None, live=False, stop_file=None, ledger=None):
        self.cfg = validate_config(cfg)
        if self.service not in self.cfg["services"]:
            deny("blocked_allowlist", "Telegram no está habilitado en la configuración.")
        self.env = os.environ if env is None else env
        name = telegram_env_name(self.cfg)
        token = self.env.get(name)
        if not token:
            deny("blocked_credentials", "Falta la credencial de Telegram del puente.")
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            deny("blocked_credentials", "La credencial de Telegram no tiene un formato válido.")
        if token.split(":", 1)[0] != str(telegram_target(self.cfg)["bot_id"]):
            deny("blocked_credentials", "La credencial no corresponde al bot de Telegram fijado.")
        self._token = token
        self.transport = transport
        self.live = live
        self.stop_file = stop_file
        self.ledger = ledger

    def _guard(self):
        require_live(self.env, self.live, self.stop_file)
        validate_config(self.cfg)

    def _call(self, method, body):
        self._guard()
        if method not in READ_METHODS + WRITE_METHODS:
            deny("blocked_allowlist", "Método de Telegram no permitido.")
        if method in WRITE_METHODS:
            if type(body.get("chat_id")) is not int or body["chat_id"] != telegram_target(self.cfg)["chat_id"]:
                deny("blocked_allowlist", "Destino de Telegram no autorizado.")
        url = "https://api.telegram.org/bot" + self._token + "/" + method
        failed = False
        status = None
        out = None
        try:
            out = self.transport.request("POST", url, headers={}, body=body)
        except TransportError as e:
            failed = True
            status = e.status if type(e.status) is int else None
        except Exception:
            failed = True
        if failed:
            # No propagar excepciones ni descripciones que puedan contener el token.
            raise TransportError(status, "Error de comunicación con Telegram.") from None
        if not isinstance(out, dict) or out.get("ok") is not True or "result" not in out:
            code = out.get("error_code") if isinstance(out, dict) else None
            raise TransportError(code if type(code) is int else None,
                                 "Telegram no confirmó la operación.") from None
        return out["result"]

    def preflight(self):
        self._guard()
        me = self._call("getMe", {})
        if (not isinstance(me, dict) or type(me.get("id")) is not int
                or me["id"] != telegram_target(self.cfg)["bot_id"] or me.get("is_bot") is not True):
            deny("blocked_allowlist", "Telegram no confirmó el bot fijado.")
        for target in (telegram_target(self.cfg)["channel"], telegram_target(self.cfg)["chat_id"]):
            chat = self._call("getChat", {"chat_id": target})
            self._check_chat(chat)
        member = self._call("getChatMember", {
            "chat_id": telegram_target(self.cfg)["chat_id"], "user_id": telegram_target(self.cfg)["bot_id"]})
        user = member.get("user") if isinstance(member, dict) else None
        if (not isinstance(member, dict) or member.get("status") != "administrator"
                or not isinstance(user, dict) or type(user.get("id")) is not int
                or user["id"] != telegram_target(self.cfg)["bot_id"]
                or any(member.get(p) is not True for p in
                       ("can_post_messages", "can_edit_messages", "can_delete_messages"))):
            deny("blocked_allowlist", "El bot no tiene los permisos de administrador requeridos en el canal.")

    def _check_chat(self, chat):
        if (not isinstance(chat, dict) or type(chat.get("id")) is not int
                or chat["id"] != telegram_target(self.cfg)["chat_id"] or chat.get("type") != "channel"
                or not self._same_channel(chat.get("username"))):
            deny("blocked_allowlist", "Telegram no confirmó el canal público fijado.")

    def _same_channel(self, username):
        expected = telegram_target(self.cfg)["channel"][1:]
        if self.cfg.get("telegram_custom") is True and isinstance(username, str):
            return username.lower() == expected.lower()
        return username == expected

    def _ledger(self):
        if self.ledger is None or self.ledger.mode != "live":
            deny("blocked_integrity", "Telegram requiere el registro local del modo real.")
        return self.ledger

    def _operation(self, ob, action):
        ledger = self._ledger()
        if not isinstance(ob, dict) or ob.get("service") != self.service or ob.get("action_applied") != action:
            deny("blocked_integrity", "Operación de Telegram incoherente.")
        pending = ledger.entry(self.service, ob.get("revision"), ob.get("request_id"))
        if pending is None or pending["status"] != "pending" or pending["action"] != action:
            deny("blocked_integrity", "La operación de Telegram no está registrada como pendiente.")
        resource = ledger.resource(self.service)
        last = 0 if resource is None else resource["revision"]
        if ob.get("previous_revision") != last:
            deny("blocked_integrity", "La operación de Telegram no corresponde a la revisión local.")
        return ledger

    def _owned(self, external_id, ob, action):
        ledger = self._operation(ob, action)
        if not isinstance(external_id, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", external_id):
            deny("blocked_integrity", "Identificador de mensaje de Telegram no válido.")
        resource = ledger.resource(self.service)
        message = ledger.telegram_message(self.service)
        if (resource is None or not resource["active"] or resource["external_id"] != external_id
                or message is None or not message["active"]
                or str(message["message_id"]) != external_id
                or message["chat_id"] != telegram_target(self.cfg)["chat_id"]):
            deny("blocked_integrity", "El mensaje de Telegram no pertenece a este puente o ya fue eliminado.")
        previous = telegram_text(sanitize_record(self.service, ob["previous_record"]))
        if previous != message["text"]:
            deny("blocked_integrity", "El contenido anterior no coincide con el mensaje registrado.")
        return int(external_id)

    def _payload(self, record, ob):
        r = checked_record(self.service, record)
        if ob.get("present") is not True or r != sanitize_record(self.service, ob.get("record")):
            deny("blocked_integrity", "El contenido de Telegram no coincide con la salida de HEL.")
        text = telegram_text(r)
        if self._token in text or len(text) > 4096:
            deny("blocked_sanitizer", "Contenido de Telegram no permitido.")
        return {
            "chat_id": telegram_target(self.cfg)["chat_id"],
            "text": text,
            "disable_web_page_preview": True,
            "link_preview_options": {"is_disabled": True},
        }

    def _message_result(self, out, text, expected=None):
        if not isinstance(out, dict):
            deny("blocked_integrity", "Telegram devolvió un mensaje inesperado.")
        self._check_chat(out.get("chat"))
        mid = out.get("message_id")
        if (type(mid) is not int or not 1 <= mid <= 9999999999999999
                or (expected is not None and mid != expected)
                or out.get("text") != text):
            deny("blocked_integrity", "Telegram devolvió un mensaje inesperado.")
        return str(mid)

    def create(self, record, ob):
        self._guard()
        ledger = self._operation(ob, "crear")
        resource = ledger.resource(self.service)
        if resource is not None and resource["active"]:
            deny("blocked_integrity", "Ya existe un mensaje de Telegram activo.")
        body = self._payload(record, ob)
        self.preflight()
        out = self._call("sendMessage", body)
        mid = self._message_result(out, body["text"])
        if ledger.telegram_message_used(mid):
            deny("blocked_integrity", "Telegram devolvió un identificador de mensaje ya utilizado.")
        return mid

    def update(self, external_id, record, ob):
        self._guard()
        mid = self._owned(external_id, ob, "actualizar")
        body = self._payload(record, ob)
        body["message_id"] = mid
        self.preflight()
        out = self._call("editMessageText", body)
        return self._message_result(out, body["text"], expected=mid)

    def delete(self, external_id, ob):
        self._guard()
        mid = self._owned(external_id, ob, "eliminar")
        if ob.get("present") is not False:
            deny("blocked_integrity", "Eliminación de Telegram incoherente.")
        self.preflight()
        out = self._call("deleteMessage", {"chat_id": telegram_target(self.cfg)["chat_id"], "message_id": mid})
        if out is not True:
            deny("blocked_integrity", "Telegram no confirmó la eliminación del mensaje.")
        return external_id

    def restore(self, external_id, record, ob):
        # Telegram no permite recuperar un mensaje eliminado: se publica uno nuevo.
        return self.create(record, ob)
