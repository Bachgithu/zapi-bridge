import hashlib
import json
import os
import re
from urllib.parse import quote

from .security import deny, require_live, sanitize_record, validate_config

def checked_record(service, record):
    """Vuelve a validar el contenido justo antes de construir la salida externa."""
    if service == "servicio_calendario":
        obj = {"title": record["title"], "detail": record["detail"],
               "meta": record["start"] + "/" + record["end"]}
    else:
        obj = {"title": record["title"], "detail": record["detail"], "meta": record["label"]}
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    # JSON puede superar 200 caracteres por escapes; los campos ya fueron validados.
    if len(raw) <= 200:
        return sanitize_record(service, raw)
    deny("blocked_sanitizer", "La salida externa supera el tamaño permitido.")

def external_key(cfg, ob):
    raw = f'{cfg["tool_id"]}:{cfg["definition_hash"]}:{ob["service"]}:{ob["revision"]}:{ob["request_id"]}'
    return hashlib.sha256(raw.encode()).hexdigest()

class GuardedAdapter:
    def __init__(self, cfg, transport, token, env=None, live=False, stop_file=None):
        self.cfg = validate_config(cfg)
        self.transport = transport
        if not token:
            deny("blocked_credentials", "Falta una credencial externa del puente.")
        self._token = token
        self.env = os.environ if env is None else env
        self.live = live
        self.stop_file = stop_file

    def _request(self, method, url, body=None):
        if method != "GET":
            require_live(self.env, self.live, self.stop_file)
        return self.transport.request(method, url, headers=self._headers(), body=body)

class GoogleCalendarAdapter(GuardedAdapter):
    service = "servicio_calendario"

    def _headers(self):
        return {"Authorization": "Bearer " + self._token}

    def _base(self):
        return "https://www.googleapis.com/calendar/v3/calendars/" + quote(self.cfg["calendar_id"], safe="")

    def _marker(self):
        return self.cfg["tool_id"] + ":" + self.cfg["definition_hash"]

    def preflight(self):
        cal = self._request("GET", self._base())
        if not isinstance(cal, dict) or cal.get("id") != self.cfg["calendar_id"] or cal.get("primary") is True:
            deny("blocked_allowlist", "Google Calendar no confirmó el calendario secundario fijado.")

    def _payload(self, record):
        r = checked_record(self.service, record)
        return {
            "summary": r["title"],
            "description": r["detail"],
            "start": {"dateTime": r["start"]},
            "end": {"dateTime": r["end"]},
            "extendedProperties": {"private": {"hifas_bridge": self._marker()}},
            "visibility": "private",
            "reminders": {"useDefault": False},
        }

    def _owned(self, external_id):
        if not isinstance(external_id, str) or not re.fullmatch(r"[a-v0-9]{5,1024}", external_id):
            deny("blocked_integrity", "Identificador de evento no válido.")
        url = self._base() + "/events/" + quote(external_id, safe="")
        event = self._request("GET", url)
        marker = ((event or {}).get("extendedProperties") or {}).get("private", {}).get("hifas_bridge")
        if marker != self._marker() or event.get("status") == "cancelled":
            deny("blocked_integrity", "El evento externo no pertenece a este puente o ya fue eliminado.")
        return url

    def create(self, record, ob):
        self.preflight()
        body = self._payload(record)
        body["id"] = external_key(self.cfg, ob)
        out = self._request("POST", self._base() + "/events?sendUpdates=none", body)
        if out.get("id") != body["id"]:
            deny("blocked_integrity", "Google Calendar devolvió un identificador inesperado.")
        return out["id"]

    def update(self, external_id, record, ob):
        self.preflight()
        url = self._owned(external_id)
        self._request("PATCH", url + "?sendUpdates=none", self._payload(record))
        return external_id

    def delete(self, external_id, ob):
        self.preflight()
        url = self._owned(external_id)
        self._request("DELETE", url + "?sendUpdates=none")
        return external_id

    def restore(self, external_id, record, ob):
        return self.create(record, ob)


class GitHubIssuesAdapter(GuardedAdapter):
    service = "servicio_github"

    def _headers(self):
        return {
            "Authorization": "Bearer " + self._token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _base(self):
        return "https://api.github.com/repos/" + self.cfg["github_repo"]

    def _marker(self):
        return "<!-- hifas-hel-bridge:" + self.cfg["tool_id"] + ":" + self.cfg["definition_hash"] + " -->"

    def preflight(self):
        repo = self._request("GET", self._base())
        if (not isinstance(repo, dict)
                or str(repo.get("full_name", "")).lower() != self.cfg["github_repo"].lower()
                or repo.get("archived") is True
                or repo.get("has_issues") is not True):
            deny("blocked_allowlist", "GitHub no confirmó el repositorio de prueba fijado.")
        # El repositorio debe llevar una marca explícita de demostración.
        topics = repo.get("topics") or []
        if "hifas-hel-demo" not in topics:
            deny("blocked_allowlist", "El repositorio no tiene el tema requerido hifas-hel-demo.")

    def _payload(self, record):
        r = checked_record(self.service, record)
        return {
            "title": r["title"],
            "body": r["detail"] + "\n\n" + self._marker(),
            "labels": [r["label"]],
        }

    def _owned(self, external_id):
        if not isinstance(external_id, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", external_id):
            deny("blocked_integrity", "Número de incidencia no válido.")
        url = self._base() + "/issues/" + external_id
        issue = self._request("GET", url)
        if (not isinstance(issue, dict) or "pull_request" in issue
                or not isinstance(issue.get("body"), str)
                or not issue["body"].endswith(self._marker())):
            deny("blocked_integrity", "La incidencia externa no pertenece a este puente.")
        return url

    def create(self, record, ob):
        self.preflight()
        out = self._request("POST", self._base() + "/issues", self._payload(record))
        number = out.get("number")
        if type(number) is not int or number < 1:
            deny("blocked_integrity", "GitHub devolvió un número de incidencia inesperado.")
        return str(number)

    def update(self, external_id, record, ob):
        self.preflight()
        url = self._owned(external_id)
        body = self._payload(record)
        # Actualizar solo título y contenido conserva las etiquetas existentes
        # y evita requerir permisos adicionales sobre etiquetas.
        body.pop("labels", None)
        self._request("PATCH", url, body)
        return external_id

    def delete(self, external_id, ob):
        # GitHub no permite borrar incidencias mediante la API normal: se cierran.
        self.preflight()
        url = self._owned(external_id)
        self._request("PATCH", url, {"state": "closed", "state_reason": "not_planned"})
        return external_id

    def restore(self, external_id, record, ob):
        if not external_id:
            return self.create(record, ob)
        self.preflight()
        url = self._owned(external_id)
        body = self._payload(record)
        body["state"] = "open"
        self._request("PATCH", url, body)
        return external_id


class DryRunAdapter:
    """Adaptador en memoria. No tiene transporte ni credenciales."""
    def __init__(self, service, cfg=None, ledger=None, env_path=None):
        self.service = service
        self.cfg = cfg
        self.operations = []
        self.ledger = ledger
        self.env_path = env_path
        self.message = None

    def _kind(self):
        from .security import adapter_kind
        return adapter_kind(self.cfg, self.service) if self.cfg is not None else None

    def _binance(self):
        from .binance import BinanceAdapter
        return BinanceAdapter(self.cfg, self.service, env_path=self.env_path, ledger=self.ledger)

    def _exchange(self, kind):
        from .exchanges import adapter_class
        return adapter_class(kind)(self.cfg, self.service, env_path=self.env_path, ledger=self.ledger)

    def preflight_order(self, action, external_id, record, ob, state):
        from .rest import build_request, _name
        from .exchanges import EXCHANGE_KINDS
        if self._kind() == "rest_api":
            build_request(self.cfg, self.service, _name(action), external_id, ob)
        elif self._kind() == "binance_spot":
            if action == "crear" and ob.get("objective") != "crear":
                deny("blocked_risk", "Binance no vuelve a crear una orden mediante deshacer.")
            self._binance().preview(action, external_id, ob)
        elif self._kind() in EXCHANGE_KINDS:
            if action == "crear" and ob.get("objective") != "crear":
                deny("blocked_risk", "El exchange no vuelve a crear una orden mediante deshacer.")
            self._exchange(self._kind()).preview(action, external_id, ob)

    def _preview(self, action, external_id, ob):
        from .rest import build_request, _name, stable_id
        kind = self._kind()
        if kind == "rest_api":
            preview = build_request(self.cfg, self.service, _name(action), external_id, ob)
            result_id = stable_id(self.cfg, ob) if action == "crear" else external_id
        elif kind in ("bybit_spot", "bybit_futures", "kucoin_spot", "kucoin_futures", "coinbase_spot"):
            x = self._exchange(kind)
            preview = x.preview(action, external_id, ob)
            result_id = external_id
            if action == "crear":
                rec = x.dry_record(ob, preview)
                x._put(rec)
                result_id = rec["client_order_id"]
        elif kind in ("binance_futures", "kraken_spot", "kraken_futures"):
            from .exchanges import client_id
            x = self._exchange(kind)
            preview = x.preview(action, external_id, ob)
            if action == "crear":
                prefix = {"binance_futures": "zapif_", "kraken_spot": "zapik_", "kraken_futures": "zapikf_"}[kind]
                result_id = client_id(prefix, self.service, ob.get("revision"))
                payload = preview.get("payload") or preview.get("validated_order") or {}
                x._put({
                    "client_order_id": result_id, "order_id": None, "txid": None,
                    "symbol": payload.get("symbol"), "pair": payload.get("pair"),
                    "side": payload.get("side"), "type": payload.get("type"),
                    "ordertype": payload.get("ordertype"), "order_type": payload.get("orderType"),
                    "test_mode": preview["test_mode"], "base_url": preview["url"].split("/fapi/")[0]
                        .split("/0/")[0].split("/derivatives/")[0] if preview.get("url") else None,
                    "status": "DRY_RUN",
                })
            else:
                result_id = external_id
        else:
            b = self._binance()
            preview = b.preview(action, external_id, ob)
            if action == "crear":
                params = preview["payload"]
                result_id = params["newClientOrderId"]
                from .binance import base_url, read_env_file
                env = read_env_file(self.env_path) if self.env_path is not None else {}
                from .testnet import guard_env
                env = guard_env(b, env)
                b._put({
                    "client_order_id": result_id, "order_id": None, "symbol": params["symbol"],
                    "side": params["side"], "type": params["type"],
                    "test_mode": preview["test_mode"], "base_url": base_url(env),
                    "status": "DRY_RUN", "notional_usdt": preview["notional_usdt"],
                })
            else:
                result_id = external_id
        self.operations.append({"action": action, "external_id": result_id, **preview})
        return result_id

    def _record_operation(self, op, method):
        if self.service == "servicio_telegram":
            from .security import telegram_target
            chat = telegram_target(self.cfg)["chat_id"] if self.cfg is not None else None
            op = {**op, "method": method, "chat_id": chat}
        self.operations.append(op)

    def create(self, record, ob):
        if self._kind():
            return self._preview("crear", None, ob)
        record = checked_record(self.service, record)
        eid = ("dry-" + str(ob["revision"])) if self.service == "servicio_calendario" else str(ob["revision"])
        self._record_operation({"action": "crear", "external_id": eid, "record": record}, "sendMessage")
        return eid

    def update(self, external_id, record, ob):
        if self._kind():
            return self._preview("actualizar", external_id, ob)
        record = checked_record(self.service, record)
        self._record_operation({"action": "actualizar", "external_id": external_id, "record": record}, "editMessageText")
        return external_id

    def delete(self, external_id, ob):
        if self._kind():
            return self._preview("eliminar", external_id, ob)
        self._record_operation({"action": "eliminar", "external_id": external_id}, "deleteMessage")
        return external_id

    def restore(self, external_id, record, ob):
        if self._kind():
            return self._preview("crear", None, ob)
        if self.service == "servicio_github" and external_id:
            record = checked_record(self.service, record)
            self.operations.append({"action": "reabrir", "external_id": external_id, "record": record})
            return external_id
        return self.create(record, ob)
