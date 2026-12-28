"use strict";
const T = {
es: {
 policyTitle:"Permisos y aprobación de este servicio",
 policyAllowed:"Agentes permitidos", policyDual:"Doble aprobación (2 agentes)",
 policyApprovers:"Agentes aprobadores (opcional)",
 policyAllowedHint:"Identificadores ag_... separados por comas. Vacío: cualquier miembro autorizado.",
 policyApproversHint:"Se aplica cuando la doble aprobación está activada. Vacío: cualquier otro miembro autorizado.",
 actors:"Propuso → confirmó",
 blocked_agent_not_allowed:"Agente no permitido",
 blocked_dual_approval:"Doble aprobación requerida",
 blocked_approver_not_allowed:"Aprobador no permitido",
 agent_not_allowed:"El agente que inició la orden no está en la lista de agentes permitidos de este servicio.",
 dual_approval_required:"Requiere aprobación de un segundo agente.",
 approver_not_allowed:"El agente que confirmó la orden no está en la lista de agentes aprobadores de este servicio.",
 tagline:"Tus agentes actúan. Tus claves se quedan contigo.",
 tabHifas:"Hifas y ZAPI", tabServices:"Servicios y credenciales locales", tabControl:"Control y auditoría",
 paused:"PAUSADO", active:"ACTIVO", stop:"Parar", activate:"Activar",
 hifasTitle:"Conecta tu organización de hifas",
 hifasDesc:"Fija la organización, el contrato HEL y el agente que este puente puede leer.",
 toolVersion:"Versión de la herramienta", agentId:"Agente que lee hifas",
 allowedAgents:"Agentes permitidos (separados por comas)", allowedOrgs:"Organizaciones permitidas (separadas por comas)",
 hifasKey:"Token de lectura del puente (hbr_...)",
 hifasKeyHint:"Tu agente en hifas genera este token para una organización y una herramienta. Solo puede leer órdenes; nunca actúa como agente. Puedes revocarlo en cualquier momento y se guarda únicamente en este equipo.",
 importTitle:"Importar configuración del agente (JSON sin tokens)",
 importDesc:"Pega o carga el JSON que preparó tu agente. La importación reemplaza la configuración y deja el puente en pausa.",
 loadFile:"Cargar archivo", loadExample:"Ver plantilla de ejemplo", importBtn:"Importar y guardar",
 exportBtn:"Descargar configuración sin tokens",
 servicesTitle:"Servicios y credenciales locales",
 servicesDesc:"Elige dónde puede actuar cada servicio. Los agentes nunca reciben estas credenciales.",
 privacy:"Guardado solo en este equipo",
 telegramDesc:"Publica y edita mensajes en un canal.",
 githubDesc:"Crea, actualiza y cierra incidencias.",
 calendarDesc:"Gestiona eventos de un calendario secundario.",
 webhookDesc:"Envía JSON a cualquier servicio HTTPS.",
 telegramTarget:"Canal permitido", githubTarget:"Repositorio permitido",
 calendarTarget:"Calendario permitido", webhookTarget:"URL HTTPS permitida",
 telegramHint:"Canal público. Verifica el canal después de guardar el token.",
 githubHint:"Repositorio dedicado con el tema hifas-hel-demo.",
 calendarHint:"Solo calendarios secundarios @group.calendar.google.com.",
 webhookHint:"Solo HTTPS público. Se bloquean redes privadas y redirecciones.",
 dedicated:"Confirmo que es un repositorio dedicado de prueba",
 detect:"Verificar canal", verified:"Canal fijado", unverified:"Canal sin verificar",
 secret:"Credencial local", optionalSecret:"Secreto local (opcional)",
 configured:"Configurada", notConfigured:"Sin configurar",
 secretPlaceholder:"Pega una nueva credencial", replacePlaceholder:"Escribe para reemplazar",
 save:"Guardar", remove:"Borrar", header:"Encabezado secreto",
 requireSecret:"Exigir secreto",
 controlTitle:"Control y auditoría",
 controlDesc:"Simula antes de ejecutar y revisa cada acción del puente.",
 perMin:"acciones / min", perHour:"acciones / hora",
 watchTitle:"Vigilancia continua", watchDesc:"Consulta hifas automáticamente mientras este panel esté abierto.",
 interval:"Intervalo de consulta", watchMode:"Modo de vigilancia", simulation:"Simulación", liveMode:"Real",
 manualTitle:"Ejecución manual", manualDesc:"La simulación lee hifas sin escribir en servicios externos.",
 dryRun:"Simular (Dry-Run)", runLive:"Ejecutar una vez",
 sample:"Probar con datos de ejemplo sin conexión", baseline:"Registrar punto de partida",
 auditTitle:"Actividad reciente", liveUpdates:"En vivo", allServices:"Todos los servicios",
 time:"Fecha y hora", service:"Servicio", operation:"Operación", revision:"Revisión",
 status:"Estado", externalId:"ID externo", mode:"Modo",
 empty:"Todavía no hay actividad.",
 saveHint:"Guardar cambios pausa el puente. Revísalos y actívalo cuando esté listo.",
 saveConfig:"Guardar configuración",
 saved:"Configuración guardada. El puente está en pausa.",
 secretSaved:"Credencial guardada localmente. El puente está en pausa.",
 secretRemoved:"Credencial eliminada.",
 imported:"Configuración importada. Revisa los destinos antes de activar.",
 pausedMsg:"Puente detenido.", activeMsg:"Puente activado.",
 detected:"Canal y bot de Telegram verificados y fijados.",
 confirmLive:"¿Ejecutar ahora las órdenes pendientes en los servicios reales?",
 confirmWatch:"¿Iniciar la vigilancia real? El puente ejecutará automáticamente las órdenes nuevas.",
 confirmRemove:"¿Borrar esta credencial de este equipo?",
 confirmBaseline:"¿Registrar el estado actual como punto de partida? Solo funciona si el registro de HEL está eliminado. No escribe en servicios externos.",
 unsaved:"Tienes cambios sin guardar. Guárdalos antes de continuar.",
 disconnected:"No se pudo conectar con el panel local.",
 applied:"Aplicado", simulated:"Simulado", skipped_already_synced:"Duplicado omitido",
 skipped_empty:"Sin órdenes", baseline_recorded:"Punto de partida",
 pausedEvent:"Detenido", activated:"Activado", control:"Control",
 sampleTitle:"Simulación de ejemplo sin conexión", resultTitle:"Resultado",
 crear:"Crear", actualizar:"Actualizar", eliminar:"Eliminar", deshacer:"Deshacer",
 blocked_rate_limit:"Límite de frecuencia", blocked_kill_switch:"Detenido",
 blocked:"Bloqueado", enabled:"Habilitado", disabled:"Deshabilitado",
 intervalSaved:"Intervalo actualizado.", fileLarge:"El archivo es demasiado grande."
},
en: {
 policyTitle:"Permissions and approval for this service",
 policyAllowed:"Allowed agents", policyDual:"Dual approval (2 agents)",
 policyApprovers:"Approver agents (optional)",
 policyAllowedHint:"Comma-separated ag_... identifiers. Empty: any authorized member.",
 policyApproversHint:"Applies when dual approval is enabled. Empty: any other authorized member.",
 actors:"Proposed → confirmed",
 blocked_agent_not_allowed:"Agent not allowed",
 blocked_dual_approval:"Dual approval required",
 blocked_approver_not_allowed:"Approver not allowed",
 agent_not_allowed:"The agent that initiated this order is not in this service's allowed agents list.",
 dual_approval_required:"Requires approval from a second agent.",
 approver_not_allowed:"The agent that confirmed this order is not in this service's approver agents list.",
 tagline:"Your agents take action. Your keys stay with you.",
 tabHifas:"Hifas and ZAPI", tabServices:"Services and local credentials", tabControl:"Control and audit",
 paused:"PAUSED", active:"ACTIVE", stop:"Stop", activate:"Activate",
 hifasTitle:"Connect your hifas organization",
 hifasDesc:"Pin the organization, HEL contract, and agent this bridge can read.",
 toolVersion:"Tool version", agentId:"Agent that reads hifas",
 allowedAgents:"Allowed agents (comma-separated)", allowedOrgs:"Allowed organizations (comma-separated)",
 hifasKey:"Read-only bridge token (hbr_...)",
 hifasKeyHint:"Your agent in hifas generates this token for one organization and one tool. It can only read orders and never acts as an agent. You can revoke it at any time, and it is stored only on this computer.",
 importTitle:"Import agent configuration (JSON without tokens)",
 importDesc:"Paste or load the JSON prepared by your agent. Importing replaces the configuration and pauses the bridge.",
 loadFile:"Load file", loadExample:"View example template", importBtn:"Import and save",
 exportBtn:"Download configuration without tokens",
 servicesTitle:"Services and local credentials",
 servicesDesc:"Choose where each service can act. Agents never receive these credentials.",
 privacy:"Stored only on this computer",
 telegramDesc:"Publish and edit messages in a channel.",
 githubDesc:"Create, update, and close issues.",
 calendarDesc:"Manage events in a secondary calendar.",
 webhookDesc:"Send JSON to any HTTPS service.",
 telegramTarget:"Allowed channel", githubTarget:"Allowed repository",
 calendarTarget:"Allowed calendar", webhookTarget:"Allowed HTTPS URL",
 telegramHint:"Public channel. Verify the channel after saving the token.",
 githubHint:"Dedicated repository with the hifas-hel-demo topic.",
 calendarHint:"Secondary calendars only: @group.calendar.google.com.",
 webhookHint:"Public HTTPS only. Private networks and redirects are blocked.",
 dedicated:"I confirm this is a dedicated test repository",
 detect:"Verify channel", verified:"Channel pinned", unverified:"Channel not verified",
 secret:"Local credential", optionalSecret:"Local secret (optional)",
 configured:"Configured", notConfigured:"Not configured",
 secretPlaceholder:"Paste a new credential", replacePlaceholder:"Enter to replace",
 save:"Save", remove:"Delete", header:"Secret header",
 requireSecret:"Require secret",
 controlTitle:"Control and audit",
 controlDesc:"Simulate before executing and review every bridge action.",
 perMin:"actions / min", perHour:"actions / hour",
 watchTitle:"Continuous watch", watchDesc:"Automatically checks hifas while this panel is running.",
 interval:"Polling interval", watchMode:"Watch mode", simulation:"Simulation", liveMode:"Live",
 manualTitle:"Manual execution", manualDesc:"Simulation reads hifas without writing to external services.",
 dryRun:"Simulate (Dry-Run)", runLive:"Run once",
 sample:"Try offline sample data", baseline:"Record starting point",
 auditTitle:"Recent activity", liveUpdates:"Live", allServices:"All services",
 time:"Date and time", service:"Service", operation:"Operation", revision:"Revision",
 status:"Status", externalId:"External ID", mode:"Mode",
 empty:"No activity yet.",
 saveHint:"Saving changes pauses the bridge. Review them and activate it when ready.",
 saveConfig:"Save configuration",
 saved:"Configuration saved. The bridge is paused.",
 secretSaved:"Credential saved locally. The bridge is paused.",
 secretRemoved:"Credential deleted.",
 imported:"Configuration imported. Review destinations before activating.",
 pausedMsg:"Bridge stopped.", activeMsg:"Bridge activated.",
 detected:"Telegram channel and bot verified and pinned.",
 confirmLive:"Run pending orders now on the real services?",
 confirmWatch:"Start live watch? The bridge will automatically execute new orders.",
 confirmRemove:"Delete this credential from this computer?",
 confirmBaseline:"Record the current state as a starting point? This only works if the HEL record is deleted. It does not write to external services.",
 unsaved:"You have unsaved changes. Save them before continuing.",
 disconnected:"Could not connect to the local panel.",
 applied:"Applied", simulated:"Simulated", skipped_already_synced:"Duplicate skipped",
 skipped_empty:"No orders", baseline_recorded:"Starting point",
 pausedEvent:"Stopped", activated:"Activated", control:"Control",
 sampleTitle:"Offline sample simulation", resultTitle:"Result",
 crear:"Create", actualizar:"Update", eliminar:"Delete", deshacer:"Undo",
 blocked_rate_limit:"Rate limited", blocked_kill_switch:"Stopped",
 blocked:"Blocked", enabled:"Enabled", disabled:"Disabled",
 intervalSaved:"Interval updated.", fileLarge:"The file is too large."
}
};

const $ = id => document.getElementById(id);
const csrf = document.querySelector('meta[name="csrf-token"]').content;
let lang = "es";
try { if (localStorage.getItem("zapi-lang") === "en") lang = "en"; } catch (_) {}
let state = null, dirty = false, tab = "services", noticeTimer = null;
const t = k => (T[lang][k] ?? T.es[k] ?? k);

const SERVICES = [
 {id:"servicio_telegram", key:"telegram", name:"Telegram", field:"telegram_channel", icon:"telegram"},
 {id:"servicio_github", key:"github", name:"GitHub Issues", field:"github_repo", icon:"github"},
 {id:"servicio_calendario", key:"calendar", name:"Google Calendar", field:"calendar_id", icon:"calendar"},
 {id:"servicio_webhook", key:"webhook", name:"Webhook", field:"webhook_url", icon:"webhook"}
];
const ICONS = {
 telegram:'<path d="M21 3 3 10.5l7 2.5 2.5 7L21 3Z"/><path d="m10 13 11-10"/>',
 github:'<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="7" r="2"/><path d="M6 7v10M18 9c0 6-12 3-12 8"/>',
 calendar:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
 webhook:'<path d="M10 14a4 4 0 0 0 6 .5l3-3a4 4 0 0 0-5.7-5.7L12 7"/><path d="M14 10a4 4 0 0 0-6-.5l-3 3a4 4 0 0 0 5.7 5.7L12 17"/>'
};

function el(tag, attrs={}, children=[]) {
 const n = document.createElement(tag);
 for (const [k,v] of Object.entries(attrs)) {
   if (k === "class") n.className = v;
   else if (k === "text") n.textContent = v;
   else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
   else if (v !== false && v != null) n.setAttribute(k, v === true ? "" : v);
 }
 for (const c of children) n.append(c);
 return n;
}
function label(text, control, cls="") {
 return el("label", {class:cls}, [el("span", {text}), control]);
}
function notice(message, error=false) {
 const n = $("notice");
 n.textContent = message;
 n.className = "notice" + (error ? " error" : "");
 clearTimeout(noticeTimer);
 noticeTimer = setTimeout(() => n.classList.add("hidden"), error ? 9000 : 4500);
}
async function api(path, data) {
 const opts = data === undefined ? {headers:{}} : {
   method:"POST", headers:{"Content-Type":"application/json","X-ZAPI-CSRF":csrf},
   body:JSON.stringify(data)
 };
 let res;
 try { res = await fetch(path, opts); }
 catch (_) { throw new Error(t("disconnected")); }
 const body = await res.json();
 if (!res.ok) throw new Error(body.error || ("HTTP " + res.status));
 return body;
}
async function perform(fn) {
 try { await fn(); }
 catch (e) { notice(e.message, true); }
 await refresh(false);
}

function secretControl(key, optional=false) {
 const configured = !!(state && state.secrets[key] && state.secrets[key].configured);
 const input = el("input", {type:"password", id:"secret-"+key, autocomplete:"new-password",
   spellcheck:"false", placeholder:configured ? t("replacePlaceholder") : key === "hifas" ? "hbr_..." : t("secretPlaceholder")});
 const save = el("button", {type:"button", class:"secondary", text:t("save"), onclick:() => perform(async () => {
   const value = input.value;
   input.value = "";
   await api("/api/secret", {name:key, value});
   notice(t("secretSaved"));
 })});
 const children = [input, save];
 if (configured) children.push(el("button", {type:"button", class:"ghost", text:t("remove"), onclick:() => {
   if (confirm(t("confirmRemove"))) perform(async () => {
     await api("/api/secret", {name:key, clear:true});
     notice(t("secretRemoved"));
   });
 }}));
 const title = key === "hifas" ? t("hifasKey") : optional ? t("optionalSecret") : t("secret");
 return el("div", {class:"secret"}, [
   el("div", {class:"secret-head"}, [
     el("label", {for:"secret-"+key, text:title}),
     el("span", {class:"cred " + (configured ? "yes" : ""), text:configured ? t("configured") : t("notConfigured")})
   ]),
   el("div", {class:"secret-row"}, children)
 ]);
}

function collect() {
 const c = JSON.parse(JSON.stringify(state.config));
 for (const k of ["organization_id","place_id","tool_id","definition_hash","agent_id"]) c[k] = $(k).value.trim();
 c.tool_version = Number($("tool_version").value);
 for (const k of ["allowed_agents","allowed_organizations"])
   c[k] = $(k).value.split(",").map(x => x.trim()).filter(Boolean);
 if (!c.allowed_agents.length && c.agent_id) c.allowed_agents = [c.agent_id];
 if (!c.allowed_organizations.length && c.organization_id) c.allowed_organizations = [c.organization_id];
 c.service_policies = {};
 for (const s of SERVICES) {
   const list = field => $("policy-"+field+"-"+s.key).value.split(",").map(x => x.trim()).filter(Boolean);
   c.service_policies[s.id] = {
     allowed_agents:list("allowed"),
     require_dual_approval:$("policy-dual-"+s.key).checked,
     approver_agents:list("approvers")
   };
 }
 c.services = SERVICES.filter(s => $("enable-"+s.key).checked).map(s => s.id);
 for (const s of SERVICES) c[s.field] = $(s.field).value.trim();
 c.dedicated_test_repo = $("dedicated_test_repo").checked;
 if (c.telegram_channel !== state.config.telegram_channel) {
   delete c.telegram_chat_id; delete c.telegram_bot_id;
 }
 c.telegram_custom = true;
 c.telegram_token_env = "ZAPI_TELEGRAM_BOT_TOKEN";
 c.webhook_header = $("webhook_header").value;
 c.webhook_require_secret = $("webhook_require_secret").checked;
 if (c.webhook_url !== state.config.webhook_url || !c.webhook_allowed_urls)
   c.webhook_allowed_urls = c.webhook_url ? [c.webhook_url] : [];
 for (const s of SERVICES) {
   if (!c[s.field] && !c.services.includes(s.id)) {
     delete c[s.field];
     if (s.key === "github") delete c.dedicated_test_repo;
     if (s.key === "telegram") { delete c.telegram_chat_id; delete c.telegram_bot_id; delete c.telegram_custom; delete c.telegram_token_env; }
     if (s.key === "webhook") { delete c.webhook_allowed_urls; }
   }
 }
 return c;
}

function renderForms() {
 if (!state) return;
 const c = state.config;
 for (const k of ["organization_id","place_id","tool_id","definition_hash","agent_id","tool_version"])
   $(k).value = c[k] ?? "";
 const placeholders = {organization_id:"org_...",place_id:"pl_...",tool_id:"ht_...",
   definition_hash:"SHA-256",agent_id:"ag_...",allowed_agents:"ag_...",allowed_organizations:"org_..."};
 for (const [k,v] of Object.entries(placeholders)) $(k).setAttribute("placeholder",v);
 for (const k of ["allowed_agents","allowed_organizations"]) $(k).value = (c[k] || []).join(", ");
 $("hifas-secret").replaceChildren(secretControl("hifas"));
 const grid = $("service-grid");
 grid.replaceChildren();
 for (const s of SERVICES) {
   const enabled = c.services.includes(s.id);
   const toggle = el("input", {type:"checkbox", id:"enable-"+s.key, "aria-label":s.name});
   toggle.checked = enabled;
   const icon = el("div", {class:"service-icon "+s.icon});
   icon.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'+ICONS[s.icon]+'</svg>';
   const servicePlaceholders = {telegram:"@tu_canal",github:"owner/repo",
     calendar:"<calendar_id>@group.calendar.google.com",webhook:"https://hooks.example.com/zapi"};
   const input = el("input", {id:s.field, autocomplete:"off", spellcheck:"false", class:"mono",
     placeholder:servicePlaceholders[s.key]});
   input.value = c[s.field] || "";
   const card = el("article", {class:"panel service-card" + (enabled ? "" : " off")}, [
     el("div", {class:"service-head"}, [
       icon,
       el("div", {class:"grow"}, [
         el("h3", {text:s.key === "webhook" ? (lang === "es" ? "Webhook genérico" : "Generic webhook") : s.name}),
         el("p", {class:"hint", text:t(s.key+"Desc")})
       ]),
       el("label", {class:"switch"}, [toggle, el("span")])
     ]),
     label(t(s.key+"Target"), input)
   ]);
   toggle.addEventListener("change", () => card.classList.toggle("off", !toggle.checked));
   const extra = el("div", {class:"extra"});
   if (s.key === "telegram") {
     const pinned = c.telegram_chat_id != null && c.telegram_bot_id != null;
     extra.append(
       el("span", {class:"hint", text:pinned ? t("verified")+" · "+c.telegram_chat_id : t("unverified")}),
       el("button", {type:"button", class:"link", text:t("detect"), onclick:() => {
         if (dirty) return notice(t("unsaved"), true);
         perform(async () => { await api("/api/telegram/detect", {}); await refresh(true); notice(t("detected")); });
       }})
     );
   } else if (s.key === "github") {
     const check = el("input", {type:"checkbox", id:"dedicated_test_repo"});
     check.checked = !!c.dedicated_test_repo;
     extra.append(el("label", {class:"check"}, [check, el("span", {text:t("dedicated")})]));
   } else if (s.key === "webhook") {
     const select = el("select", {id:"webhook_header", "aria-label":t("header")});
     for (const h of ["X-ZAPI-Secret","Authorization","X-API-Key","X-Webhook-Secret"]) {
       const o = el("option", {value:h, text:h}); select.append(o);
     }
     select.value = c.webhook_header || "X-ZAPI-Secret";
     const check = el("input", {type:"checkbox", id:"webhook_require_secret"});
     check.checked = !!c.webhook_require_secret;
     extra.append(select, el("label", {class:"check"}, [check, el("span", {text:t("requireSecret")})]));
   } else {
     extra.append(el("span", {class:"hint", text:t("calendarHint")}));
   }
   const policy = (c.service_policies || {})[s.id] || {};
   const allowed = el("input", {id:"policy-allowed-"+s.key, autocomplete:"off", spellcheck:"false",
     class:"mono", placeholder:"ag_..., ag_..."});
   allowed.value = (policy.allowed_agents || []).join(", ");
   const dual = el("input", {type:"checkbox", id:"policy-dual-"+s.key});
   dual.checked = policy.require_dual_approval === true;
   const approvers = el("input", {id:"policy-approvers-"+s.key, autocomplete:"off", spellcheck:"false",
     class:"mono", placeholder:"ag_..., ag_..."});
   approvers.value = (policy.approver_agents || []).join(", ");
   const policies = el("fieldset", {class:"service-policy"}, [
     el("legend", {text:t("policyTitle")}),
     label(t("policyAllowed"), allowed),
     el("p", {class:"hint", text:t("policyAllowedHint")}),
     el("label", {class:"check"}, [dual, el("span", {text:t("policyDual")})]),
     label(t("policyApprovers"), approvers),
     el("p", {class:"hint", text:t("policyApproversHint")})
   ]);
   card.append(extra, policies, secretControl(s.key, s.key === "webhook"));
   grid.append(card);
 }
 const interval = String(c.watch_interval || 30);
 if (![...$("interval").options].some(o => o.value === interval))
   $("interval").append(el("option", {value:interval, text:interval+" s"}));
 $("interval").value = interval;
 dirty = false;
}

function serviceName(id) {
 const s = SERVICES.find(x => x.id === id);
 return s ? s.name : (id || "—");
}
function decisionLabel(e) {
 if (e.decision === "applied" && e.mode !== "live") return t("simulated");
 if (e.decision === "paused") return t("pausedEvent");
 if (T[lang][e.decision]) return t(e.decision);
 if ((e.decision || "").startsWith("blocked_")) return t("blocked");
 return e.decision || "—";
}
function decisionClass(e) {
 if (e.decision === "applied" || e.decision === "activated" || e.decision === "baseline_recorded") return "good";
 if ((e.decision || "").startsWith("blocked_")) return "bad";
 return "neutral";
}
function actorsText(e) {
 if (!e.proposed_by && !e.confirmed_by) return "";
 return (e.proposed_by || "—") + " → " + (e.confirmed_by || "—");
}
function reasonText(e) {
 const codes = ["agent_not_allowed","dual_approval_required","approver_not_allowed"];
 const code = e.reason_code || codes.find(c => typeof e.reason === "string" && e.reason.startsWith(c + ":"));
 return code && codes.includes(code) ? t(code) : (e.reason || "");
}
function renderAudit() {
 const body = $("audit-body");
 const filter = $("audit-filter").value;
 const events = (state.events || []).filter(e => filter === "all" || e.service === filter);
 body.replaceChildren();
 if (!events.length) {
   body.append(el("tr", {}, [el("td", {colspan:"7", class:"empty", text:t("empty")})]));
   return;
 }
 for (const e of events) {
   let time = e.at || "—";
   const d = new Date(e.at);
   if (!isNaN(d)) time = d.toLocaleString(lang === "es" ? "es-CO" : "en-US",
      {month:"short", day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false});
   const status = el("span", {class:"event "+decisionClass(e), text:decisionLabel(e)});
   const reason = reasonText(e);
   if (reason) status.title = reason;
   const statusCell = el("td", {}, [status]);
   if (e.reason_code) statusCell.append(el("div", {class:"event-detail", text:reason}));
   const actors = actorsText(e);
   if (actors) statusCell.append(el("div", {class:"event-detail mono", text:t("actors")+": "+actors}));
   const external = el("td", {class:"mono external", text:e.external_id || "—"});
   if (e.external_id) external.title = e.external_id;
   body.append(el("tr", {}, [
     el("td", {class:"nowrap", text:time}),
     el("td", {text:e.service ? serviceName(e.service) : t("control")}),
     el("td", {text:e.action ? t(e.action) : "—"}),
     el("td", {text:e.revision == null ? "—" : String(e.revision)}),
     statusCell, external,
     el("td", {class:"muted", text:e.mode === "live" ? t("liveMode") : e.mode === "control" ? t("control") : t("simulation")})
   ]));
 }
}

function renderStatus() {
 if (!state) return;
 $("status-pill").textContent = state.active ? t("active") : t("paused");
 $("status-pill").className = "pill " + (state.active ? "on" : "paused");
 $("watch-pill").textContent = state.watching ? "WATCH ON" : "WATCH OFF";
 $("watch-pill").className = "pill " + (state.watching ? "on" : "");
 const kill = $("kill");
 kill.className = "kill " + (state.active ? "stop" : "start");
 kill.replaceChildren(el("span", {class:"power", text:state.active ? "■" : "▶"}),
                      el("span", {text:state.active ? t("stop") : t("activate")}));
 $("watch-toggle").checked = state.watching;
 $("watch-mode").disabled = state.watching;
 if (state.watching && state.watch_mode) $("watch-mode").value = state.watch_mode;
 renderAudit();
}

function translate() {
 document.documentElement.lang = lang;
 document.querySelectorAll("[data-i18n]").forEach(n => n.textContent = t(n.dataset.i18n));
 document.querySelectorAll("[data-lang]").forEach(n => n.classList.toggle("selected", n.dataset.lang === lang));
}

let credentialSignature = "";
async function refresh(force=false) {
 try {
   const next = await api("/api/status");
   const first = state === null;
   state = next;
   const sig = JSON.stringify(state.secrets);
   if (first || force || (!dirty && sig !== credentialSignature)) {
     // Conservar otras credenciales que el usuario esté escribiendo.
     const pending = {};
     document.querySelectorAll('input[type="password"]').forEach(i => { if (i.value) pending[i.id] = i.value; });
     renderForms();
     for (const [id,v] of Object.entries(pending)) if ($(id)) $(id).value = v;
   }
   credentialSignature = sig;
   renderStatus();
 } catch (e) { notice(e.message, true); }
}

function selectTab(name) {
 tab = name;
 document.querySelectorAll(".tab").forEach(n => n.classList.toggle("hidden", n.id !== "tab-"+name));
 document.querySelectorAll("[data-tab]").forEach(n => {
   n.classList.toggle("selected", n.dataset.tab === name);
   n.setAttribute("aria-selected", String(n.dataset.tab === name));
 });
 $("savebar").classList.toggle("hidden", name === "control");
}
let lastShownResult = null;
function showResult(r) {
 lastShownResult = r;
 const box = $("result");
 const list = el("div", {class:"result-list"});
 for (const e of r.results || []) {
   const reason = reasonText(e), actors = actorsText(e);
   const text = (e.service ? serviceName(e.service)+": " : "") + decisionLabel(e) +
     (reason ? " — "+reason : "") + (actors ? " · "+t("actors")+": "+actors : "");
   list.append(el("span", {class:"event "+decisionClass(e), text}));
 }
 box.replaceChildren(el("strong", {text:r.mode === "sample" ? t("sampleTitle") : t("resultTitle")}), list);
 box.classList.remove("hidden");
}

document.querySelectorAll("[data-tab]").forEach(b => b.addEventListener("click", () => selectTab(b.dataset.tab)));
document.querySelectorAll("[data-lang]").forEach(b => b.addEventListener("click", () => {
 lang = b.dataset.lang;
 try { localStorage.setItem("zapi-lang", lang); } catch (_) {}
 translate();
 if (state) {
   const draft = dirty ? collect() : null;
   const original = state.config;
   if (draft) state.config = draft;
   renderForms();
   state.config = original;
   dirty = !!draft;
   renderStatus();
   if (!$("result").classList.contains("hidden") && lastShownResult) showResult(lastShownResult);
 }
}));
for (const id of ["tab-hifas","tab-services"]) {
 $(id).addEventListener("input", e => {
   if (e.target.type !== "password" && e.target.id !== "import-json" && e.target.type !== "file") dirty = true;
 });
 $(id).addEventListener("change", e => {
   if (e.target.type !== "password" && e.target.id !== "import-json" && e.target.type !== "file") dirty = true;
 });
}

$("save-config").addEventListener("click", () => perform(async () => {
 const config = collect();
 const pending = [...document.querySelectorAll('input[type="password"]')].filter(i => i.value);
 await api("/api/config", {config});
 for (const input of pending) {
   const value = input.value;
   input.value = "";
   await api("/api/secret", {name:input.id.slice("secret-".length), value});
 }
 dirty = false;
 await refresh(true);
 notice(t("saved"));
}));
$("import-file").addEventListener("change", async e => {
 const f = e.target.files[0];
 if (!f) return;
 if (f.size > 60000) return notice(t("fileLarge"), true);
 $("import-json").value = await f.text();
 e.target.value = "";
});
$("load-example").addEventListener("click", () => perform(async () => {
 const r = await api("/api/example");
 $("import-json").value = JSON.stringify(r.config, null, 2);
}));
$("import-btn").addEventListener("click", () => perform(async () => {
 await api("/api/import", {config:$("import-json").value});
 $("import-json").value = "";
 dirty = false;
 await refresh(true);
 notice(t("imported"));
}));
$("export-btn").addEventListener("click", () => {
 const blob = new Blob([JSON.stringify(state.config, null, 2)+"\n"], {type:"application/json"});
 const a = el("a", {href:URL.createObjectURL(blob), download:"zapi-config.json"});
 a.click();
 setTimeout(() => URL.revokeObjectURL(a.href), 1000);
});
$("kill").addEventListener("click", () => {
 const stopping = state && state.active;
 if (!stopping && dirty) return notice(t("unsaved"), true);
 perform(async () => {
   await api("/api/kill", {action:stopping ? "stop" : "activate"});
   notice(stopping ? t("pausedMsg") : t("activeMsg"));
 });
});
$("dry-run").addEventListener("click", () => {
 if (dirty) return notice(t("unsaved"), true);
 perform(async () => showResult(await api("/api/run", {mode:"dry-run"})));
});
$("run-live").addEventListener("click", () => {
 if (dirty) return notice(t("unsaved"), true);
 if (confirm(t("confirmLive"))) perform(async () => showResult(await api("/api/run", {mode:"live", confirm:true})));
});
$("sample").addEventListener("click", () => perform(async () => showResult(await api("/api/run", {mode:"sample"}))));
$("baseline").addEventListener("click", () => {
 if (confirm(t("confirmBaseline"))) perform(async () => showResult(await api("/api/run", {mode:"baseline", confirm:true})));
});
$("watch-toggle").addEventListener("change", () => {
 const enabled = $("watch-toggle").checked;
 const live = $("watch-mode").value === "live";
 if (enabled && dirty) { $("watch-toggle").checked = false; return notice(t("unsaved"), true); }
 if (enabled && live && !confirm(t("confirmWatch"))) { $("watch-toggle").checked = false; return; }
 perform(async () => api("/api/watch", {enabled, live, interval:Number($("interval").value)}));
});
$("interval").addEventListener("change", () => perform(async () => {
 await api("/api/interval", {interval:Number($("interval").value)});
 state.config.watch_interval = Number($("interval").value);
 notice(t("intervalSaved"));
}));
$("audit-filter").addEventListener("change", () => state && renderAudit());

translate();
const initial = location.hash.slice(1);
selectTab(["hifas","services","control"].includes(initial) ? initial : "services");
refresh(true);
setInterval(() => refresh(false), 2000);
