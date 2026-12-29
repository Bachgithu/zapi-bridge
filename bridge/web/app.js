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
 tabHifas:"Hifas y ZAPI", tabServices:"Servicios y credenciales locales", tabExchanges:"Exchanges", exchangesDesc:"Conecta tus cuentas de exchange. Usa llaves sin permiso de retiro; nunca salen de esta computadora.", tabControl:"Control y auditoría",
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
 localHttpNote:"Este panel corre solo en tu computador (127.0.0.1, sin salir a internet). Si tu navegador o antivirus muestra un aviso genérico por usar http://, puedes ignorarlo o pegar las llaves directamente en el archivo .env de esta carpeta con el Bloc de notas.",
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
 tabHifas:"Hifas and ZAPI", tabServices:"Services and local credentials", tabExchanges:"Exchanges", exchangesDesc:"Connect your exchange accounts. Use keys without withdrawal permission; they never leave this computer.", tabControl:"Control and audit",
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
 localHttpNote:'This panel runs strictly on your computer (127.0.0.1, no internet traffic). If your browser or security tool shows a generic http:// warning, you can ignore it or paste your keys directly into the local .env file in this folder.',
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

T.es.tabTrading = "Trading"; T.en.tabTrading = "Trading";
const $ = id => document.getElementById(id);
const csrf = document.querySelector('meta[name="csrf-token"]').content;
let lang = "es";
try { if (localStorage.getItem("zapi-lang") === "en") lang = "en"; } catch (_) {}
let binanceAccountResult = null;
let state = null, dirty = false, tab = "services", noticeTimer = null;
const t = k => (T[lang][k] ?? T.es[k] ?? k);

const SERVICES = [
 {id:"servicio_telegram", key:"telegram", name:"Telegram", field:"telegram_channel", icon:"telegram"},
 {id:"servicio_github", key:"github", name:"GitHub Issues", field:"github_repo", icon:"github"},
 {id:"servicio_calendario", key:"calendar", name:"Google Calendar", field:"calendar_id", icon:"calendar"},
 {id:"servicio_webhook", key:"webhook", name:"Webhook", field:"webhook_url", icon:"webhook"},
 {id:"servicio_rest", key:"rest", name:"REST", field:"rest_endpoint_url", icon:"webhook", adapter:"rest_api"},
 {id:"servicio_binance", key:"binance", name:"Binance Spot", field:"binance_main", icon:"binance", adapter:"binance_spot"}
];
const ICONS = {
 telegram:'<path d="M21 3 3 10.5l7 2.5 2.5 7L21 3Z"/><path d="m10 13 11-10"/>',
 github:'<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="7" r="2"/><path d="M6 7v10M18 9c0 6-12 3-12 8"/>',
 calendar:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
 binance:'<path d="m12 3 4 4-4 4-4-4 4-4Z"/><path d="m5 10 4 4-4 4-4-4 4-4Z"/><path d="m19 10 4 4-4 4-4-4 4-4Z"/><path d="m12 17 4 4-4 0"/>',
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

// Servidores de exchange (guardados en .env, fuera de config.json).
// Se guardan junto con las credenciales de su tarjeta o con "Guardar configuración",
// y los cambios aún no guardados se conservan cuando el panel se vuelve a dibujar.
function snapshotLocalUrls() {
 const out = {};
 document.querySelectorAll("input[data-url-kind]").forEach(input => {
   if (input.value !== (input.dataset.savedUrl || "")) out[input.id] = input.value;
 });
 return out;
}
function restoreLocalUrls(drafts) {
 for (const [id, v] of Object.entries(drafts || {})) if ($(id)) $(id).value = v;
}
async function savePendingUrls(scope) {
 const root = scope || document;
 for (const input of [...root.querySelectorAll("input[data-url-kind]")]) {
   const value = input.value.trim();
   if (value === (input.dataset.savedUrl || "").trim()) continue;
   if (input.dataset.urlKind === "binance_spot") await api("/api/binance-url", {base_url: value});
   else await api("/api/exchange-url", {adapter: input.dataset.urlKind, base_url: value});
   input.dataset.savedUrl = value;
 }
}

function secretControl(key, optional=false, customTitle=null, envField=null) {
 const configured = !!(state && state.secrets[key] && state.secrets[key].configured);
 const input = el("input", {type:"password", id:"secret-"+key, autocomplete:"new-password",
   spellcheck:"false", placeholder:configured ? t("replacePlaceholder") : key === "hifas" ? "hbr_..." : t("secretPlaceholder")});
 const save = el("button", {type:"button", class:"secondary", text:t("save"), onclick:() => perform(async () => {
   const card = save.closest(".service-card");
   if (card) await savePendingUrls(card);
   const value = input.value;
   input.value = "";
   const body = {name:key, value};
   if (envField && $(envField)) body.env_var = $(envField).value.trim() || "REST_API_SECRET";
   await api("/api/secret", body);
   notice(t("secretSaved"));
 })});
 const children = [input, save];
 if (configured) children.push(el("button", {type:"button", class:"ghost", text:t("remove"), onclick:() => {
   if (confirm(t("confirmRemove"))) perform(async () => {
     await api("/api/secret", {name:key, clear:true});
     notice(t("secretRemoved"));
   });
 }}));
 const title = customTitle || (key === "hifas" ? t("hifasKey") : optional ? t("optionalSecret") : t("secret"));
 return el("div", {class:"secret"}, [
   el("div", {class:"secret-head"}, [
     el("label", {for:"secret-"+key, text:title}),
     el("span", {class:"cred " + (configured ? "yes" : ""), text:configured ? t("configured") : t("notConfigured")})
   ]),
   el("div", {class:"secret-row"}, children)
 ]);
}

const L = (es, en) => lang === "es" ? es : en;
const ADAPTER_FIELDS = {
 rest:[
  {k:"create_url",type:"text",es:"URL de creación (opcional)",en:"Create URL (optional)",ph:"https://api.example.com/items"},
  {k:"update_url",type:"text",es:"URL de actualización (opcional)",en:"Update URL (optional)",ph:"https://api.example.com/items/{{external_id}}"},
  {k:"delete_url",type:"text",es:"URL de eliminación (opcional)",en:"Delete URL (optional)",ph:"https://api.example.com/items/{{external_id}}"},
  {k:"create_method",type:"select",es:"Método para crear",en:"Create method",def:"POST"},
  {k:"update_method",type:"select",es:"Método para actualizar",en:"Update method",def:"PUT"},
  {k:"delete_method",type:"select",es:"Método para eliminar",en:"Delete method",def:"DELETE"},
  {k:"auth_type",type:"select",es:"Autenticación",en:"Authentication",def:"bearer"},
  {k:"auth_header_name",type:"text",es:"Encabezado de la clave API",en:"API key header",def:"X-API-Key",ph:"X-API-Key"},
  {k:"secret_env_var",type:"text",es:"Variable local de la credencial",en:"Local credential variable",def:"REST_API_SECRET",ph:"REST_API_SECRET"},
  {k:"static_headers",type:"json",es:"Encabezados estáticos no secretos (JSON)",en:"Static non-secret headers (JSON)",ph:'{"Notion-Version":"2022-06-28"}',full:true},
  {k:"payload_template",type:"template",es:"Plantilla JSON del contenido (opcional)",en:"JSON payload template (optional)",ph:'{"data":{{record}},"revision":{{revision}}}',full:true},
  {k:"send_raw_record_json",type:"check",es:"Enviar el registro JSON directamente",en:"Send the JSON record directly"},
  {k:"id_json_path",type:"text",es:"Ruta del identificador en la respuesta",en:"Identifier path in response",ph:"data.id"},
  {k:"allow_local",type:"check",es:"Permitir servidor local de pruebas (loopback)",en:"Allow local test server (loopback)"}
 ],
 binance:[
  {k:"allowed_symbols",type:"list",es:"Pares permitidos (USDT)",en:"Allowed pairs (USDT)",ph:"BTCUSDT, ETHUSDT",full:true},
  {k:"allowed_sides",type:"list",es:"Lados permitidos",en:"Allowed sides",def:["BUY","SELL"],ph:"BUY, SELL"},
  {k:"allowed_order_types",type:"list",es:"Tipos de orden permitidos",en:"Allowed order types",def:["MARKET","LIMIT"],ph:"MARKET, LIMIT"},
  {k:"max_notional_usdt",type:"number",es:"Máximo por orden (USDT)",en:"Maximum per order (USDT)",def:15},
  {k:"test_mode",type:"check",es:"Modo de prueba: solo validar órdenes",en:"Test mode: only validate orders",def:true}
 ],
 binance_futures:[
  {k:"allowed_symbols",type:"list",es:"Contratos permitidos (USDT)",en:"Allowed contracts (USDT)",ph:"BTCUSDT, ETHUSDT",full:true},
  {k:"allowed_sides",type:"list",es:"Lados permitidos",en:"Allowed sides",def:["BUY","SELL"],ph:"BUY, SELL"},
  {k:"allowed_order_types",type:"list",es:"Tipos de orden permitidos",en:"Allowed order types",def:["MARKET","LIMIT"],ph:"MARKET, LIMIT"},
  {k:"max_notional_usdt",type:"number",es:"Máximo por orden (USDT)",en:"Maximum per order (USDT)",def:15},
  {k:"max_leverage",type:"number",es:"Apalancamiento máximo (1-20)",en:"Maximum leverage (1-20)",def:3},
  {k:"allow_reduce_only",type:"check",es:"Permitir órdenes reduceOnly",en:"Allow reduceOnly orders",def:true},
  {k:"test_mode",type:"check",es:"Modo de prueba: solo validar órdenes (/fapi/v1/order/test)",en:"Test mode: only validate orders (/fapi/v1/order/test)",def:true}
 ],
 kraken_spot:[
  {k:"allowed_pairs",type:"list",es:"Pares permitidos",en:"Allowed pairs",ph:"XBTUSD, ETHUSD",full:true},
  {k:"allowed_sides",type:"list",es:"Lados permitidos",en:"Allowed sides",def:["buy","sell"],ph:"buy, sell"},
  {k:"allowed_order_types",type:"list",es:"Tipos de orden permitidos",en:"Allowed order types",def:["market","limit"],ph:"market, limit"},
  {k:"max_notional_usd",type:"number",es:"Máximo por orden (USD)",en:"Maximum per order (USD)",def:15},
  {k:"test_mode",type:"check",es:"Modo de prueba: solo validar órdenes (validate=true)",en:"Test mode: only validate orders (validate=true)",def:true}
 ],
 kraken_futures:[
  {k:"allowed_symbols",type:"list",es:"Contratos permitidos",en:"Allowed contracts",ph:"PF_XBTUSD, PF_ETHUSD",full:true},
  {k:"allowed_sides",type:"list",es:"Lados permitidos",en:"Allowed sides",def:["buy","sell"],ph:"buy, sell"},
  {k:"allowed_order_types",type:"list",es:"Tipos de orden permitidos",en:"Allowed order types",def:["mkt","lmt"],ph:"mkt, lmt"},
  {k:"max_notional_usd",type:"number",es:"Máximo por orden (USD)",en:"Maximum per order (USD)",def:15},
  {k:"max_leverage",type:"number",es:"Apalancamiento máximo (1-20)",en:"Maximum leverage (1-20)",def:3},
  {k:"test_mode",type:"check",es:"Modo de prueba: validar localmente y verificar la autenticación, sin enviar órdenes",en:"Test mode: validate locally and verify authentication, without sending orders",def:true}
 ]
};
const EXCHANGES = {
 binance_futures:{title:"Binance Futuros USDS-M (binance_futures)",
  desc:["Órdenes de futuros firmadas localmente con límites de importe y apalancamiento.","Locally signed futures orders with notional and leverage limits."],
  server:"BINANCE_FUTURES_BASE_URL", def:"https://testnet.binancefuture.com",
  test:["Probar conexión / leer cuenta Binance Futuros","Test Binance Futures connection / read account"],
  endpoint:"/api/binance-futures/test-account", name:["Binance Futuros","Binance Futures"],
  testLabel:["MODO PRUEBA (/fapi/v1/order/test)","TEST MODE (/fapi/v1/order/test)"],
  demo:b => b.startsWith("https://testnet.binancefuture.com") || b.startsWith("https://demo-fapi.binance.com"),
  secrets:[["binance_key","Binance API Key"],["binance_secret","Binance API Secret"],["binance_futures_key","Binance Futures API Key"],["binance_futures_secret","Binance Futures API Secret"],["binance_proxy",null]],
  hint:["Se recomienda doble aprobación. MARKET requiere quantity; si no indicas notional_usdt, el importe se verifica con el precio de marca. Las claves de Futuros son opcionales: si faltan, se usan BINANCE_API_KEY y BINANCE_API_SECRET.",
        "Dual approval is recommended. MARKET requires quantity; if notional_usdt is omitted, the notional is checked with the mark price. Futures keys are optional: if missing, BINANCE_API_KEY and BINANCE_API_SECRET are used."]},
 kraken_spot:{title:"Kraken Spot (kraken_spot)",
  desc:["Órdenes Spot firmadas localmente con HMAC-SHA512 y límites de riesgo.","Locally signed Spot orders with HMAC-SHA512 and risk limits."],
  server:"KRAKEN_BASE_URL", def:"https://api.kraken.com",
  test:["Probar conexión / leer saldos Kraken","Test Kraken connection / read balances"],
  endpoint:"/api/kraken-spot/test-account", name:["Kraken Spot","Kraken Spot"],
  testLabel:["MODO PRUEBA (validate=true)","TEST MODE (validate=true)"], demo:() => false,
  secrets:[["kraken_key","Kraken API Key"],["kraken_secret","Kraken API Secret (base64)"],["binance_proxy",null]],
  hint:["Se recomienda doble aprobación. limit usa volume y price; market requiere notional_usd o cost (o volume con oflags=viqc). En modo prueba Kraken valida la orden con validate=true sin colocarla.",
        "Dual approval is recommended. limit uses volume and price; market requires notional_usd or cost (or volume with oflags=viqc). In test mode Kraken validates the order with validate=true without placing it."]},
 kraken_futures:{title:"Kraken Futures (kraken_futures)",
  desc:["Órdenes de futuros firmadas localmente (Authent) con límites de importe y apalancamiento.","Locally signed futures orders (Authent) with notional and leverage limits."],
  server:"KRAKEN_FUTURES_BASE_URL", def:"https://demo-futures.kraken.com",
  test:["Probar conexión / leer cuenta Kraken Futures","Test Kraken Futures connection / read account"],
  endpoint:"/api/kraken-futures/test-account", name:["Kraken Futures","Kraken Futures"],
  testLabel:["MODO PRUEBA (validación local + autenticación)","TEST MODE (local validation + authentication)"],
  demo:b => b.startsWith("https://demo-futures.kraken.com"),
  secrets:[["kraken_futures_key","Kraken Futures API Key"],["kraken_futures_secret","Kraken Futures API Secret (base64)"],["binance_proxy",null]],
  hint:["Se recomienda doble aprobación. lmt usa size y limitPrice; mkt requiere notional_usd. En modo prueba se validan los límites y la autenticación firmada (GET accounts) sin enviar la orden. Con Demo Futures y test_mode=false se envían órdenes con fondos de demostración.",
        "Dual approval is recommended. lmt uses size and limitPrice; mkt requires notional_usd. In test mode the limits and signed authentication (GET accounts) are checked without sending the order. With Demo Futures and test_mode=false, orders use demo funds."]}
};
const MORE_EXCHANGES = {
 bybit_spot:["Bybit Spot","Bybit Spot","BYBIT_BASE_URL","https://api.bybit.com","bybit","Bybit",
  "Cuenta unificada (V5). Stop o take profit en el exchange; no se combinan ambos en spot. Sin endpoint de prueba: en modo prueba la validación es local.",
  "Unified account (V5). Stop or take profit on the exchange; spot cannot combine both. No test endpoint: test mode validates locally."],
 bybit_futures:["Bybit Futuros","Bybit Futures","BYBIT_BASE_URL","https://api.bybit.com","bybit","Bybit",
  "Perpetuos USDT en modo One-way. Usa las mismas claves que Bybit Spot. El modo de margen es de toda la cuenta; si no se pide uno, se conserva el actual.",
  "USDT perpetuals in One-way mode. Shares keys with Bybit Spot. Margin mode is account-wide; the current one is kept unless one is requested."],
 kucoin_spot:["KuCoin Spot","KuCoin Spot","KUCOIN_BASE_URL","https://api.kucoin.com","kucoin","KuCoin",
  "Cuenta clásica. Escribe los pares sin guion (BTCUSDT). Stop o take profit en el exchange; no se combinan ambos en spot.",
  "Classic account. Write pairs without a dash (BTCUSDT). Stop or take profit on the exchange; spot cannot combine both."],
 kucoin_futures:["KuCoin Futuros","KuCoin Futures","KUCOIN_FUTURES_BASE_URL","https://api-futures.kucoin.com","kucoin","KuCoin",
  "Perpetuos USDT en modo One-way (BTCUSDT = XBTUSDTM). La cantidad va en el activo base. El stop cierra toda la posición.",
  "USDT perpetuals in One-way mode (BTCUSDT = XBTUSDTM). Quantity is in the base asset. The stop closes the whole position."],
 coinbase_spot:["Coinbase Spot","Coinbase Spot","COINBASE_BASE_URL","https://api.coinbase.com","coinbase","Coinbase",
  "Solo spot. Clave CDP con algoritmo ECDSA; pega la clave privada PEM completa. Pares sin guion (BTCUSD, BTCUSDC). SL+TP usa una orden bracket.",
  "Spot only. CDP key with the ECDSA algorithm; paste the whole PEM private key. Pairs without a dash (BTCUSD, BTCUSDC). SL+TP uses a bracket order."]
};
for (const [k,[es,en,server,def,fam,brand,hes,hen]] of Object.entries(MORE_EXCHANGES)) {
 const fut = k.endsWith("_futures"), cb = fam === "coinbase";
 ADAPTER_FIELDS[k] = (fut ? ADAPTER_FIELDS.binance_futures : ADAPTER_FIELDS.binance).map(f => ({...f,
  ...(f.k === "test_mode" ? {es:"Modo de prueba: solo validar órdenes", en:"Test mode: only validate orders"} : {}),
  ...(cb && f.k === "allowed_symbols" ? {es:"Pares permitidos (USD, USDC, USDT)", en:"Allowed pairs (USD, USDC, USDT)", ph:"BTCUSD, ETHUSD"} : {}),
  ...(cb && f.k === "max_notional_usdt" ? {es:"Máximo por orden (USD)", en:"Maximum per order (USD)"} : {})}));
 const sec = [[fam+"_key", cb ? "Coinbase API Key name" : brand+" API Key"], [fam+"_secret", cb ? "Coinbase private key (ECDSA PEM)" : brand+" API Secret"]];
 if (fam === "kucoin") sec.push(["kucoin_passphrase","KuCoin API Passphrase"]);
 if (k === "kucoin_futures") sec.push(["kucoin_futures_key","KuCoin Futures API Key"],["kucoin_futures_secret","KuCoin Futures API Secret"],["kucoin_futures_passphrase","KuCoin Futures Passphrase"]);
 EXCHANGES[k] = {title:es+" ("+k+")", more:true,
  desc:["Órdenes firmadas localmente con límites de riesgo.","Locally signed orders with risk limits."],
  server, def, test:["Probar conexión / leer cuenta "+es,"Test "+en+" connection / read account"],
  endpoint:"/api/"+k.replace("_","-")+"/test-account", name:[es,en],
  testLabel:["MODO PRUEBA (sin órdenes)","TEST MODE (no orders)"],
  demo:b => b.startsWith("https://api-testnet.bybit.com") || b.startsWith("https://api-demo.bybit.com"),
  secrets:[...sec,["binance_proxy",null]], hint:[hes,hen]};
}
const EXCHANGE_KINDS = Object.keys(EXCHANGES);
// Adapters listed in status.disabled_adapters (UNVERIFIED_ADAPTERS in bridge/exchanges.py) are shown as "coming soon".
function adapterDisabled(kind) { return !!kind && !!state && Array.isArray(state.disabled_adapters) && state.disabled_adapters.includes(kind); }
const COMING_SOON = () => L("Próximamente: aún no disponible, pendiente de verificación con dinero real.",
                            "Coming soon: not yet available, pending real-money verification.");
const exchangeAccountResults = {};
function isNewService(s) { return s.adapter === "rest_api" || s.adapter === "binance_spot" || EXCHANGE_KINDS.includes(s.adapter); }
function adapterFields(s) { return ADAPTER_FIELDS[s.adapter === "rest_api" ? "rest" : s.adapter === "binance_spot" ? "binance" : s.adapter] || []; }
function fieldId(s,k) { return "adapter-"+s.key+"-"+k; }

function collectAdapters(c) {
 const adapters = JSON.parse(JSON.stringify(c.service_adapters || {}));
 for (const s of SERVICES) {
   if (!isNewService(s)) continue;
   const enabled = c.services.includes(s.id);
   if (!enabled && !adapters[s.id]) {
     // Conservar lo que el usuario haya escrito aunque el servicio esté desactivado.
     const touched = adapterFields(s).some(f => {
       const n = $(fieldId(s,f.k));
       return n && n.dataset && n.dataset.touched === "1";
     });
     const main = $(s.field);
     if (!touched && !(main && main.value.trim())) continue;
   }
   const out = {adapter:s.adapter};
   if (s.adapter === "rest_api") {
     const main = $(s.field).value.trim();
     if (main) out.endpoint_url = main;
   }
   for (const f of adapterFields(s)) {
     const n = $(fieldId(s,f.k));
     if (!n) continue;
     if (f.type === "check") { out[f.k] = n.checked; continue; }
     const v = n.value.trim();
     if (f.type === "list") {
       out[f.k] = v.split(",").map(x => x.trim().toUpperCase()).filter(Boolean);
     } else if (f.type === "number") {
       out[f.k] = v === "" ? null : Number(v);
       if (f.k === "max_leverage" && out[f.k] !== null && Number.isInteger(out[f.k]) === false) out[f.k] = out[f.k];
     } else if (f.type === "json") {
       if (v) {
         try { out[f.k] = JSON.parse(v); }
         catch (_) {
           if (enabled) throw new Error(L("Encabezados estáticos: JSON no válido.","Static headers: invalid JSON."));
         }
       }
     } else if (v) out[f.k] = v;
   }
   adapters[s.id] = out;
 }
 if (Object.keys(adapters).length) c.service_adapters = adapters;
}

function showBinanceAccount(box, out) {
 box.replaceChildren();
 if (!out || out.ok !== true) {
   box.className = "binance-account full bad";
   box.append(el("p", {class:"account-line", text:L("No se pudo conectar con Binance. ","Could not connect to Binance. ") + ((out && out.error) || "")}));
   return;
 }
 box.className = "binance-account full good";
 const yes = v => v ? L("sí","yes") : L("no","no");
 box.append(el("p", {class:"account-line", text:L("Conexión autenticada correctamente","Authenticated connection successful")
   + " · " + L("Tipo de cuenta: ","Account type: ") + (out.account_type || "—")
   + " · canTrade: " + yes(out.can_trade)}));
 const keyWithdraw = out.api_key_can_withdraw;
 if (keyWithdraw === true || keyWithdraw === false) {
   box.append(el("p", {class:"account-line", text:L("Permiso de retiro de la API key: ","API key withdrawal permission: ")
     + (keyWithdraw ? L("Activo (recomendado desactivar)","Enabled (disabling it is recommended)") : L("Desactivado","Disabled"))}));
 }
 const list = Array.isArray(out.nonzero_balances) ? out.nonzero_balances : [];
 if (!list.length) {
   box.append(el("p", {class:"account-line", text:L("Conexión autenticada correctamente — saldo actual: 0","Authenticated connection successful — current balance: 0")}));
 } else {
   const ul = el("ul", {class:"account-balances"});
   for (const b of list) ul.append(el("li", {class:"mono", text:`${b.asset}: ${L("libre","free")} ${b.free} · ${L("bloqueado","locked")} ${b.locked}`}));
   box.append(ul);
   if (out.nonzero_total > list.length) box.append(el("p", {class:"hint", text:L(`Mostrando ${list.length} de ${out.nonzero_total} activos con saldo.`, `Showing ${list.length} of ${out.nonzero_total} assets with balance.`)}));
 }
 box.append(el("p", {class:"hint", text:L("Activos revisados: ","Assets checked: ") + (out.total_assets_checked ?? "—") + (out.base_url ? " · " + out.base_url : "")}));
 if (keyWithdraw === true) box.append(el("p", {class:"account-warning", text:L(out.warning || "La clave API tiene permiso de retiro; se recomienda desactivarlo.", out.warning_en || "The API key has withdrawal permission; disabling it is recommended.")}));
}

function binanceBadge(test, base) {
 let text, cls;
 if (test) { text = L("MODO PRUEBA (/order/test)","TEST MODE (/order/test)"); cls = "safe"; }
 else if (base && (base.startsWith("https://testnet.binance.vision") || base.startsWith("https://demo-api.binance.com"))) {
   text = L("TESTNET — órdenes con saldo ficticio","TESTNET — orders with test funds"); cls = "warn";
 } else { text = L("LIVE — dinero real","LIVE — real money"); cls = "danger"; }
 return el("span", {class:"safety-badge "+cls, text});
}

function exchangeBadge(kind, test, base) {
 const x = EXCHANGES[kind];
 if (test) return el("span", {class:"safety-badge safe", text:L(...x.testLabel)});
 if (x.demo(base || "")) return el("span", {class:"safety-badge warn", text:L("DEMO/TESTNET — órdenes con saldo ficticio","DEMO/TESTNET — orders with test funds")});
 return el("span", {class:"safety-badge danger", text:L("LIVE — dinero real","LIVE — real money")});
}

function showExchangeAccount(box, kind, out) {
 box.replaceChildren();
 const name = L(...EXCHANGES[kind].name);
 if (!out || out.ok !== true) {
   box.className = "binance-account full bad";
   const err = out ? (lang === "en" ? (out.error_en || out.error) : out.error) : "";
   box.append(el("p", {class:"account-line", text:L(`No se pudo conectar con ${name}. `, `Could not connect to ${name}. `) + (err || "")}));
   return;
 }
 box.className = "binance-account full good";
 const yes = v => v ? L("sí","yes") : L("no","no");
 const ul = el("ul", {class:"account-balances"});
 if (kind === "binance_futures") {
   box.append(el("p", {class:"account-line", text:L("Conexión autenticada correctamente","Authenticated connection successful")
     + " · canTrade: " + yes(out.can_trade)
     + " · " + L("Saldo total: ","Total wallet balance: ") + (out.total_wallet_balance ?? "—")
     + " · " + L("Disponible: ","Available: ") + (out.available_balance ?? "—")
     + " · " + L("PnL no realizado: ","Unrealized PnL: ") + (out.total_unrealized_profit ?? "—")
     + " · " + L("Posiciones abiertas: ","Open positions: ") + (out.open_positions_count ?? "—")}));
   for (const a of (out.nonzero_assets || [])) ul.append(el("li", {class:"mono", text:`${a.asset}: ${a.wallet_balance} (${L("disponible","available")} ${a.available_balance ?? "—"})`}));
 } else if (EXCHANGES[kind].more) {
   if ((out.dangerous || []).length) box.className = "binance-account full bad";
   box.append(el("p", {class:"account-line", text:L("Conexión autenticada correctamente","Authenticated connection successful")
     + (out.can_trade === undefined ? "" : " · canTrade: " + yes(out.can_trade))}));
   for (const w of (out.warnings || [])) box.append(el("p", {class:"account-warning", text:w}));
   for (const b of (out.balances || [])) ul.append(el("li", {class:"mono", text:b.asset+": "+b.balance+(b.available == null ? "" : " ("+L("disponible","available")+" "+b.available+")")}));
 } else if (kind === "kraken_spot") {
   box.append(el("p", {class:"account-line", text:L("Conexión autenticada correctamente","Authenticated connection successful")}));
   for (const b of (out.nonzero_balances || [])) ul.append(el("li", {class:"mono", text:`${b.asset}: ${b.balance}`}));
 } else {
   box.append(el("p", {class:"account-line", text:L("Conexión autenticada correctamente","Authenticated connection successful")
     + (out.demo ? " · " + L("Demo Futures","Demo Futures") : "")}));
   for (const a of (out.accounts || [])) {
     const parts = [a.account + (a.type ? ` (${a.type})` : "")];
     for (const f of ["portfolioValue","collateralValue","availableMargin","pnl","balanceValue"]) if (a[f] !== undefined) parts.push(`${f}: ${a[f]}`);
     if (a.nonzero_balances) parts.push(Object.entries(a.nonzero_balances).map(([k,v]) => `${k}: ${v}`).join(", "));
     ul.append(el("li", {class:"mono", text:parts.join(" · ")}));
   }
 }
 if (ul.children.length) box.append(ul);
 else box.append(el("p", {class:"account-line", text:L("Saldo actual: 0","Current balance: 0")}));
 box.append(el("p", {class:"hint", text:(out.base_url || "")}));
}

function renderExchange(s, c, box, badges) {
 const kind = s.adapter, x = EXCHANGES[kind];
 if (adapterDisabled(kind)) {
   badges.append(el("span", {class:"safety-badge warn", text:L("PRÓXIMAMENTE","COMING SOON")}));
   box.append(badges, el("p", {class:"hint full", text:COMING_SOON()}));
   return;
 }
 const options = (c.service_adapters || {})[s.id] || {};
 const base = ((state.exchange_connections || {})[kind] || {}).base_url || x.def;
 badges.append(exchangeBadge(kind, options.test_mode !== false, base),
   el("span", {class:"safety-badge safe", text:L("Sin retiros ni transferencias","No withdrawals or transfers")}),
   el("span", {class:"safety-badge safe", text:L("Claves solo en .env local","Keys only in local .env")}));
 box.append(badges);
 for (const f of adapterFields(s)) {
   const id = fieldId(s,f.k);
   const value = options[f.k] !== undefined ? options[f.k] : f.def;
   let n;
   if (f.type === "check") {
     n = el("input", {id,type:"checkbox"});
     n.checked = value === true;
   } else {
     n = el("input", {id,type:f.type === "number" ? "number" : "text",class:"mono",
       autocomplete:"off",spellcheck:"false",placeholder:f.ph || "",
       min:f.type === "number" ? "0" : null,step:f.type === "number" ? (f.k === "max_leverage" ? "1" : "any") : null});
     n.value = value == null ? "" : Array.isArray(value) ? value.join(", ") : String(value);
   }
   n.addEventListener("input", () => { n.dataset.touched = "1"; });
   n.addEventListener("change", () => { n.dataset.touched = "1"; });
   const title = L(f.es,f.en);
   box.append(f.type === "check" ? el("label", {class:"check full"},[n,el("span",{text:title})])
                                : label(title,n,f.full ? "full" : ""));
 }
 box.append(el("p", {class:"hint full",text:L(...x.hint)}));
 const test = box.querySelector("#"+fieldId(s,"test_mode"));
 if (test) test.addEventListener("change", () => badges.replaceChild(exchangeBadge(kind, test.checked, base), badges.firstChild));
 const url = el("input", {id:"exchange-base-"+s.key,class:"mono",autocomplete:"off",spellcheck:"false",
   placeholder:x.def,"data-local":"1","data-url-kind":kind,"data-saved-url":base});
 url.value = base;
 const save = el("button", {type:"button",class:"secondary",text:L("Guardar servidor","Save server"),onclick:() => {
   perform(async () => {
     await api("/api/exchange-url",{adapter:kind, base_url:url.value.trim()});
     await refresh(true);
     notice(L("Servidor guardado.","Server saved."));
   });
 }});
 box.append(label(L(`Servidor (${x.server}, guardado en .env)`, `Server (${x.server}, saved in .env)`),
   el("div",{class:"secret-row"},[url,save]),"full"));
 const result = el("div", {id:"exchange-account-"+s.key, class:"binance-account full", role:"status"});
 const testBtn = el("button", {type:"button", class:"secondary", id:"exchange-test-"+s.key,
   text:L(...x.test), onclick:() => {
   if (dirty) return notice(t("unsaved"),true);
   testBtn.disabled = true;
   result.textContent = L("Consultando (solo lectura)…","Checking (read-only)…");
   result.className = "binance-account full";
   savePendingUrls(testBtn.closest(".service-card")).then(() => api(x.endpoint, {})).then(out => {
     exchangeAccountResults[s.key] = out;
     showExchangeAccount(result, kind, out);
   }).catch(e => {
     exchangeAccountResults[s.key] = {ok:false, error:e.message};
     showExchangeAccount(result, kind, exchangeAccountResults[s.key]);
   }).finally(() => { testBtn.disabled = false; });
 }});
 box.append(el("div", {class:"row wrap full"}, [testBtn]), result);
 if (exchangeAccountResults[s.key]) showExchangeAccount(result, kind, exchangeAccountResults[s.key]);
}

function renderAdapter(s, c, card) {
 if (EXCHANGE_KINDS.includes(s.adapter)) {
   const box = el("div", {class:"adapter-fields"});
   renderExchange(s, c, box, el("div", {class:"row wrap"}));
   card.append(box);
   return;
 }
 const options = (c.service_adapters || {})[s.id] || {};
 const box = el("div", {class:"adapter-fields"});
 const badges = el("div", {class:"row wrap"});
 const base = (state.binance_connection || {}).base_url || "https://testnet.binance.vision";
 if (s.adapter === "binance_spot") {
   badges.append(binanceBadge(options.test_mode !== false, base),
     el("span", {class:"safety-badge safe", text:L("Solo Spot · sin retiros ni transferencias","Spot only · no withdrawals or transfers")}));
 } else {
   badges.append(el("span", {class:"safety-badge safe", text:L("Destino fijado localmente","Locally pinned destination")}),
     el("span", {class:"safety-badge safe", text:L("Sin redirecciones","No redirects")}));
 }
 card.append(badges);
 for (const f of adapterFields(s)) {
   const id = fieldId(s,f.k);
   const value = options[f.k] !== undefined ? options[f.k] : f.def;
   let n;
   if (f.type === "select") {
     n = el("select", {id});
     const choices = f.k === "auth_type"
       ? [["bearer","Bearer"],["api_key_header",L("Clave API en encabezado","API key header")],
          ["basic","Basic"],["none",L("Sin autenticación","No authentication")]]
       : ["POST","PUT","PATCH","DELETE"].map(x => [x,x]);
     for (const [v,txt] of choices) n.append(el("option", {value:v,text:txt}));
     n.value = value;
   } else if (f.type === "check") {
     n = el("input", {id,type:"checkbox"});
     n.checked = value === true;
   } else if (f.type === "json" || f.type === "template") {
     n = el("textarea", {id,class:"mono",rows:"2",spellcheck:"false",placeholder:f.ph || ""});
     n.value = value == null ? "" : typeof value === "string" ? value : JSON.stringify(value);
   } else {
     n = el("input", {id,type:f.type === "number" ? "number" : "text",class:"mono",
       autocomplete:"off",spellcheck:"false",placeholder:f.ph || "",
       min:f.type === "number" ? "0" : null,step:f.type === "number" ? "any" : null});
     n.value = value == null ? "" : Array.isArray(value) ? value.join(", ") : String(value);
   }
   n.addEventListener("input", () => { n.dataset.touched = "1"; });
   n.addEventListener("change", () => { n.dataset.touched = "1"; });
   const title = L(f.es,f.en);
   box.append(f.type === "check" ? el("label", {class:"check full"},[n,el("span",{text:title})])
                                : label(title,n,f.full ? "full" : ""));
 }
 if (s.adapter === "rest_api") {
   box.append(el("p", {class:"hint full",text:L(
     "Marcadores: {{record}}, {{objective}}, {{revision}}, {{service}}, {{request_id}}, {{proposed_by}}, {{confirmed_by}}. Para Basic, guarda usuario:contraseña.",
     "Placeholders: {{record}}, {{objective}}, {{revision}}, {{service}}, {{request_id}}, {{proposed_by}}, {{confirmed_by}}. For Basic, save user:password.")}));
 } else {
   box.append(el("p", {class:"hint full",text:L(
     "Se recomienda activar la doble aprobación. MARKET usa quoteOrderQty; LIMIT usa quantity y price.",
     "Dual approval is recommended. MARKET uses quoteOrderQty; LIMIT uses quantity and price.")}));
   const test = box.querySelector("#"+fieldId(s,"test_mode"));
   test.addEventListener("change", () => badges.replaceChild(binanceBadge(test.checked,base),badges.firstChild));
   const url = el("input", {id:"binance-base-"+s.key,class:"mono",autocomplete:"off",spellcheck:"false",
     placeholder:"https://testnet.binance.vision","data-local":"1","data-url-kind":"binance_spot","data-saved-url":base});
   url.value = base;
   const save = el("button", {type:"button",class:"secondary",text:L("Guardar servidor","Save server"),onclick:() => {
     perform(async () => {
       await api("/api/binance-url",{base_url:url.value.trim()});
       await refresh(true);
       notice(L("Servidor de Binance guardado.","Binance server saved."));
     });
   }});
   box.append(label(L("Servidor de Binance (guardado en .env)","Binance server (saved in .env)"),
     el("div",{class:"secret-row"},[url,save]),"full"));
   const result = el("div", {id:"binance-account-"+s.key, class:"binance-account full", role:"status"});
   const testBtn = el("button", {type:"button", class:"secondary", id:"binance-test-"+s.key,
     text:L("Probar conexión / leer cuenta Binance","Test Binance connection / read account"), onclick:() => {
     if (dirty) return notice(t("unsaved"),true);
     testBtn.disabled = true;
     result.textContent = L("Consultando Binance (solo lectura)…","Checking Binance (read-only)…");
     result.className = "binance-account full";
     savePendingUrls(testBtn.closest(".service-card")).then(() => api("/api/binance/test-account", {})).then(out => {
       binanceAccountResult = out;
       showBinanceAccount(result, out);
     }).catch(e => {
       binanceAccountResult = {ok:false, error:e.message};
       showBinanceAccount(result, binanceAccountResult);
     }).finally(() => { testBtn.disabled = false; });
   }});
   box.append(el("div", {class:"row wrap full"}, [testBtn]), result);
   if (binanceAccountResult) showBinanceAccount(result, binanceAccountResult);
 }
 card.append(box);
}

function syncCustomServices(c) {
 for (let i=SERVICES.length-1;i>=0;i--) if (SERVICES[i].custom) SERVICES.splice(i,1);
 for (const [id,o] of Object.entries(c.service_adapters || {})) {
   if (SERVICES.some(s => s.id === id)) continue;
   const rest = o.adapter === "rest_api";
   SERVICES.push({id,key:"custom-"+id,name:id,field:"main-"+id,icon:rest ? "webhook" : "binance",
     adapter:o.adapter,custom:true});
 }
 // Offer the newer exchanges to configurations saved before they existed.
 for (const k of Object.keys(MORE_EXCHANGES)) {
   const id = "servicio_"+k;
   if (!SERVICES.some(s => s.id === id || s.adapter === k))
     SERVICES.push({id,key:"custom-"+id,name:id,field:"main-"+id,icon:"binance",adapter:k,custom:true,offered:true});
 }
}

function collect() {
 const c = JSON.parse(JSON.stringify(state.config));
 for (const k of ["organization_id","place_id","tool_id","definition_hash","agent_id"]) c[k] = $(k).value.trim();
 c.tool_version = Number($("tool_version").value);
 for (const k of ["allowed_agents","allowed_organizations"])
   c[k] = $(k).value.split(",").map(x => x.trim()).filter(Boolean);
 if (!c.allowed_agents.length && c.agent_id) c.allowed_agents = [c.agent_id];
 if (!c.allowed_organizations.length && c.organization_id) c.allowed_organizations = [c.organization_id];
 // Keep policies of strategy keys, which have no service card.
 c.service_policies = Object.fromEntries(Object.entries(c.service_policies || {}).filter(([id]) => !SERVICES.some(s => s.id === id)));
 for (const s of SERVICES) {
   const list = field => $("policy-"+field+"-"+s.key).value.split(",").map(x => x.trim()).filter(Boolean);
   if (s.offered && !$("enable-"+s.key).checked) continue;
   c.service_policies[s.id] = {
     allowed_agents:list("allowed"),
     require_dual_approval:$("policy-dual-"+s.key).checked,
     approver_agents:list("approvers")
   };
 }
 c.services = SERVICES.filter(s => $("enable-"+s.key).checked).map(s => s.id);
 for (const s of SERVICES) if (!s.adapter) c[s.field] = $(s.field).value.trim();
 if (typeof collectAdapters === "function" && SERVICES.some(s => s.adapter)) collectAdapters(c);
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
   if (s.adapter) continue;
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
 const grid = $("service-grid"), xgrid = $("exchange-grid");
 grid.replaceChildren(); xgrid.replaceChildren();
 syncCustomServices(c);
 for (const s of SERVICES) {
   const enabled = c.services.includes(s.id);
   const toggle = el("input", {type:"checkbox", id:"enable-"+s.key, "aria-label":s.name});
   toggle.checked = enabled;
   const soon = adapterDisabled(s.adapter);
   if (soon) { toggle.checked = false; toggle.disabled = true; }
   const icon = el("div", {class:"service-icon "+s.icon});
   icon.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'+ICONS[s.icon]+'</svg>';
   const servicePlaceholders = {telegram:"@tu_canal",github:"owner/repo",
     calendar:"<calendar_id>@group.calendar.google.com",webhook:"https://hooks.example.com/zapi"};
   const input = el("input", {id:s.field, autocomplete:"off", spellcheck:"false", class:"mono",
     placeholder:servicePlaceholders[s.key]});
   input.value = c[s.field] || "";
   let title = s.key === "webhook" ? (lang === "es" ? "Webhook genérico" : "Generic webhook") : s.name;
   let desc = isNewService(s) ? "" : t(s.key+"Desc");
   if (isNewService(s)) {
     const rest = s.adapter === "rest_api";
     const exch = EXCHANGES[s.adapter];
     title = rest ? L("REST genérico","Generic REST") + " (rest_api)" : exch ? exch.title : "Binance Spot (binance_spot)";
     if (s.custom) title += " · " + s.id;
     if (soon) title += L(" · Próximamente"," · Coming soon");
     desc = rest ? L("Conecta cualquier API REST con la configuración local.","Connect any REST API using local configuration.")
                 : exch ? L(...exch.desc) : L("Órdenes Spot firmadas localmente con límites de riesgo.","Locally signed Spot orders with risk limits.");
     if (rest) {
       input.value = ((c.service_adapters || {})[s.id] || {}).endpoint_url || "";
       input.setAttribute("placeholder","https://api.example.com/items");
     }
   }
   const card = el("article", {class:"panel service-card" + (enabled ? "" : " off")}, [
     el("div", {class:"service-head"}, [
       icon,
       el("div", {class:"grow"}, [
         el("h3", {text:title}),
         el("p", {class:"hint", text:desc})
       ]),
       el("label", {class:"switch"}, [toggle, el("span")])
     ]),
   ]);
   if (!isNewService(s)) card.append(label(t(s.key+"Target"), input));
   else if (s.adapter === "rest_api") card.append(label(L("URL principal de la API","Main API URL"),input));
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
   } else if (isNewService(s)) {
     renderAdapter(s,c,card);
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
   if (isNewService(s)) {
     card.append(policies);
     if (s.adapter === "rest_api") {
       const name = s.custom ? "rest:"+s.id : "rest";
       card.append(secretControl(name,false,L("Credencial local REST","Local REST credential"),fieldId(s,"secret_env_var")));
     } else if (EXCHANGES[s.adapter] && soon) {
       card.append(el("p", {class:"hint", text:COMING_SOON()}));
     } else if (EXCHANGES[s.adapter]) {
       for (const [key, title] of EXCHANGES[s.adapter].secrets) {
         if (key === "binance_proxy") card.append(secretControl(key, true, L("Proxy HTTP (opcional)","HTTP proxy (optional)")));
         else if (key.startsWith("binance_futures") || key.startsWith("kucoin_futures")) card.append(secretControl(key, true, title + L(" (opcional)"," (optional)")));
         else card.append(secretControl(key, false, title));
       }
     } else {
       card.append(secretControl("binance_key",false,"Binance API Key"),
                   secretControl("binance_secret",false,"Binance API Secret"),
                   secretControl("binance_proxy",true,L("Proxy de Binance (opcional)","Binance proxy (optional)")));
     }
   } else {
     card.append(extra, policies, secretControl(s.key, s.key === "webhook"));
   }
   (s.adapter === "binance_spot" || EXCHANGE_KINDS.includes(s.adapter) ? xgrid : grid).append(card);
 }
 for (const o of document.querySelectorAll("#sub-cred-kind option")) {
   if (adapterDisabled(o.value)) { o.disabled = true; if (!o.dataset.soon) { o.dataset.soon = "1"; o.textContent += L(" (próximamente)"," (coming soon)"); } }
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
 if (["trade_opened","trade_tp_hit","trade_breakeven","trade_protected"].includes(e.decision)) return "good";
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
   if (e.reason_code || (reason && e.service && !["servicio_telegram","servicio_github","servicio_calendario","servicio_webhook"].includes(e.service)))
     statusCell.append(el("div", {class:"event-detail", text:reason}));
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
   const sig = JSON.stringify([state.secrets, state.binance_connection || null, state.exchange_connections || null]);
   if (first || force || (!dirty && sig !== credentialSignature)) {
     // Conservar otras credenciales que el usuario esté escribiendo.
     const pending = {};
     document.querySelectorAll('input[type="password"]').forEach(i => { if (i.value) pending[i.id] = i.value; });
     const urlDrafts = snapshotLocalUrls();
     // Conservar cambios de configuración aún no guardados al redibujar (p. ej. tras guardar una credencial).
     const keepDirty = !first && dirty;
     const draft = keepDirty ? collect() : null;
     const original = state.config;
     if (draft) state.config = draft;
     try { renderForms(); } finally { state.config = original; }
     dirty = keepDirty;
     for (const [id,v] of Object.entries(pending)) if ($(id)) $(id).value = v;
     restoreLocalUrls(urlDrafts);
   }
   credentialSignature = sig;
   syncTradingUI();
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
 $("savebar").classList.toggle("hidden", name === "control" || name === "trading");
 if (name === "trading" && typeof trLoad === "function" && state) trLoad();
}
let lastShownResult = null;
function showResult(r) {
 lastShownResult = r;
 const box = $("result");
 const list = el("div", {class:"result-list"});
 const rows = (r.results || []).flatMap(e => e.decision === "mirrored" ? e.results.map(x => ({...x, service:x.target_service})) : [e]);
 for (const e of rows) {
   const reason = reasonText(e), actors = actorsText(e);
   const text = (e.service ? serviceName(e.service)+": " : "") + decisionLabel(e) +
     (reason ? " — "+reason : "") + (actors ? " · "+t("actors")+": "+actors : "");
   list.append(el("span", {class:"event "+decisionClass(e), text}));
 }
 box.replaceChildren(el("strong", {text:r.mode === "sample" ? t("sampleTitle") : t("resultTitle")}), list);
 for (const op of r.operations || []) {
   if (!op.adapter) continue;
   const details = {url:op.url, method:op.method, auth_type:op.auth_type, payload:op.payload};
   for (const k of ["headers","test_mode","notional_usdt","message"]) if (op[k] !== undefined) details[k] = op[k];
   box.append(el("div", {class:"preview"}, [
     el("strong", {text:serviceName(op.service)+" · "+L("Solicitud simulada","Simulated request")}),
     el("pre", {class:"mono", text:JSON.stringify(details,null,2)})
   ]));
 }
 box.classList.remove("hidden");
}

document.querySelectorAll("[data-tab]").forEach(b => b.addEventListener("click", () => selectTab(b.dataset.tab)));
document.querySelectorAll("[data-lang]").forEach(b => b.addEventListener("click", () => {
 lang = b.dataset.lang;
 try { localStorage.setItem("zapi-lang", lang); } catch (_) {}
 translate();
 if (state) {
   const draft = dirty ? collect() : null;
   const urlDrafts = snapshotLocalUrls();
   const original = state.config;
   if (draft) state.config = draft;
   renderForms();
   state.config = original;
   dirty = !!draft;
   restoreLocalUrls(urlDrafts);
   syncTradingUI();
   renderStatus();
   if (!$("result").classList.contains("hidden") && lastShownResult) showResult(lastShownResult);
 }
}));
for (const id of ["tab-hifas","tab-services","tab-exchanges"]) {
 $(id).addEventListener("input", e => {
   if (e.target.type !== "password" && e.target.id !== "import-json" && e.target.type !== "file" && !e.target.dataset.local) dirty = true;
 });
 $(id).addEventListener("change", e => {
   if (e.target.type !== "password" && e.target.id !== "import-json" && e.target.type !== "file" && !e.target.dataset.local) dirty = true;
 });
}

$("save-config").addEventListener("click", () => perform(async () => {
 const config = collect();
 const pending = [...document.querySelectorAll('input[type="password"]')].filter(i => i.value);
 await savePendingUrls();
 await api("/api/config", {config});
 for (const input of pending) {
   const value = input.value;
   input.value = "";
   const name = input.id.slice("secret-".length);
   const body = {name, value};
   if (name === "rest" || name.startsWith("rest:")) {
     const service = name === "rest" ? "servicio_rest" : name.slice(5);
     body.env_var = ((config.service_adapters || {})[service] || {}).secret_env_var || "REST_API_SECRET";
   }
   await api("/api/secret", body);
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
 trSyncImportRisk();
 e.target.value = "";
});
$("load-example").addEventListener("click", () => perform(async () => {
 const r = await api("/api/example");
 $("import-json").value = JSON.stringify(r.config, null, 2);
 trSyncImportRisk();
}));
$("import-btn").addEventListener("click", () => perform(async () => {
 trSyncImportRisk();
 await api("/api/import", {config:$("import-json").value});
 $("import-json").value = "";
 trSyncImportRisk();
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
 trUpdateRiskWarnings();
 notice(t("intervalSaved"));
}));
$("audit-filter").addEventListener("change", () => state && renderAudit());

translate();
const initial = location.hash.slice(1);
selectTab(["hifas","services","exchanges","control","trading"].includes(initial) ? initial : "services");
refresh(true);
setInterval(() => refresh(false), 2000);

/* --- Trading: subaccounts, copy trading, profiles, protections and order builder --- */
const trLabels = {
 trade_opened:["Entrada ejecutada","Entry filled"], trade_tp_hit:["Take profit ejecutado","Take profit filled"],
 trade_breakeven:["Stop en breakeven","Stop at breakeven"], trade_closed:["Operación cerrada","Trade closed"],
 trade_protected:["Protección restablecida","Protection restored"], trade_cancelled:["Operación cancelada","Trade cancelled"],
 blocked_protection_failed:["Sin stop: posición cerrada","No stop: position closed"],
 blocked_emergency_close_failed:["URGENTE: cierre fallido","URGENT: close failed"],
 blocked_stop_loss_required:["Falta stop loss","Stop loss required"],
 blocked_stop_loosening:["Riesgo adicional bloqueado","Added risk blocked"],
 blocked_unsupported:["No admitido por el exchange","Unsupported by exchange"],
 blocked_follower_guard:["Bloqueado por tus reglas","Blocked by your rules"],
 skipped_already_copied:["Ya copiado","Already copied"], skipped_no_position:["Sin posición","No position"],
 skipped_below_min_notional:["Bajo el mínimo","Below minimum"], monitor:["Seguimiento","Monitoring"],
 blocked_price_deviation:["Omitida por deslizamiento","Skipped: slippage"],
 copy_stopped:["Copia detenida","Copying stopped"], copy_resumed:["Copia reanudada","Copying resumed"],
 copy_halted:["Pausada por el líder","Halted by leader"], skipped_copy_stopped:["Copia detenida: omitida","Copying stopped: skipped"],
 skipped_leader_halted:["Líder en pausa: omitida","Leader halted: skipped"], skipped_tp_already_hit:["TP ya ejecutado","TP already filled"],
 leader_published:["Publicado como líder","Published as leader"], leader_halted:["Estrategia pausada","Strategy halted"],
 blocked_leader_halted:["Estrategia en pausa","Strategy halted"], skipped_leader_stream:["Estrategia propia","Own strategy"],
 skipped_no_stop:["Sin stop: no publicada","No stop: not published"], blocked_publish:["No se pudo publicar","Could not publish"],
 leader_watch_fallback:["Vigilante por consulta","Watcher polling"], blocked_stats_rewritten:["Historial alterado","History rewritten"]
};
const trActions = () => ({open:L("Abrir","Open"), close:L("Cerrar","Close"), cancel_entry:L("Cancelar entrada","Cancel entry"),
 modify_entry:L("Modificar entrada","Modify entry"), move_stop:L("Mover stop","Move stop"),
 modify_tp:L("Modificar take profit","Modify take profit"), set_trailing:L("Trailing stop","Trailing stop"), halt:L("Pausar","Halt"), resume:L("Reanudar","Resume")});
function trTranslateLabels() {
 for (const [k,[es,en]] of Object.entries(trLabels)) { T.es[k]=es; T.en[k]=en; }
 const names = trActions();
 for (const a in names) for (const [p,n] of [["copy_","Copy"],["mirror_",L("Espejo","Mirror")],["managed_",""]])
   T[lang][p+a] = (n ? n+" · " : "") + names[a];
}
const trClone = o => JSON.parse(JSON.stringify(o));
let trSig = "", trData = {trades:[], capabilities:{}}, trDraft = {}, trLast = 0;
const trVenues = {binance_futures:"Binance Futures", binance_spot:"Binance Spot", kraken_futures:"Kraken Futures", kraken_spot:"Kraken Spot",
 bybit_spot:"Bybit Spot", bybit_futures:"Bybit Futures", kucoin_spot:"KuCoin Spot", kucoin_futures:"KuCoin Futures", coinbase_spot:"Coinbase Spot"};

function trField(id, text, value, opts, ph) {
 let c;
 if (opts) {
   c = el("select", {id}, opts.map(o => { const [v,n] = Array.isArray(o) ? o : [o,o]; return el("option", {value:v, text:n}); }));
   c.value = value ?? "";
 } else {
   c = el("input", {id, placeholder:ph || "", autocomplete:"off", spellcheck:"false", class:"mono"});
   c.value = value ?? "";
 }
 return [label(text, c), c];
}
const trList = s => s.split(",").map(x => x.trim()).filter(Boolean);

// Generic form: defs = [key, label, kind|options, placeholder]
function trForm(prefix, defs, values, blank) {
 const box = el("div", {class:"tr-grid"}), ctl = {};
 for (const [k,text,kind,ph] of defs) {
   let opts = null, val = values[k];
   if (Array.isArray(kind)) opts = (blank === null ? [] : [["", blank]]).concat(kind);
   else if (kind === "bool") { opts = (blank === null ? [] : [["", blank]]).concat([["true",L("Sí","Yes")],["false","No"]]); if (val != null) val = String(val); }
   if (Array.isArray(val)) val = val.join(",");
   const [l,c] = trField(prefix+"-"+k, text, val, opts, ph);
   ctl[k]=c; box.append(l);
 }
 return {box, ctl, read() {
   const out = {};
   for (const [k,,kind] of defs) {
     const v = ctl[k].value.trim();
     if (!v) continue;
     out[k] = kind === "int" || kind === "num" ? Number(v) : kind === "bool" ? v === "true" : kind === "list" ? trList(v) : v;
     if (typeof out[k] === "number" && !isFinite(out[k])) throw new Error(L("Número no válido: ","Invalid number: ")+k);
   }
   return out;
 }};
}
function trButton(id, text, fn, cls="secondary") {
 return el("button", {type:"button", id, class:cls, text, onclick:() => perform(fn)});
}
function trPanel(title, desc, ...kids) {
 return el("section", {class:"panel"}, [el("h3", {text:title}), el("p", {class:"hint", text:desc}), ...kids]);
}
async function trSaved(msg) { trSig = ""; await refresh(true); notice(msg + " " + L("El puente quedó en pausa.","The bridge is paused.")); }

const trSel = {
 type:() => [["MARKET",L("Mercado","Market")],["LIMIT",L("Límite","Limit")]],
 tif:["GTC","IOC","FOK"],
 margin:() => [["isolated",L("Aislado (isolated)","Isolated")],["cross",L("Cruzado (cross)","Cross")]],
 trigger:() => [["mark",L("Precio de marca (mark)","Mark price")],["last",L("Último precio (last)","Last price")],["index",L("Índice (Kraken, Bybit, KuCoin)","Index (Kraken, Bybit, KuCoin)")]],
 be:() => [["0",L("Desactivado","Off")]].concat([1,2,3,4].map(n => [String(n), L("Tras TP","After TP")+n])),
 unsup:() => [["reject",L("Rechazar la orden","Reject the order")],["skip",L("Omitir esa opción","Skip that option")]]
};
function trStyleDefs(typeKey) {
 return [[typeKey,L("Tipo de entrada","Entry type"),trSel.type()], ["time_in_force","Time in force",trSel.tif],
  ["post_only","Post-only","bool"], ["leverage",L("Apalancamiento","Leverage"),"int","5"],
  ["margin_mode",L("Modo de margen (futuros)","Margin mode (futures)"),trSel.margin()],
  ["trigger_type",L("Precio de disparo de SL/TP","SL/TP trigger price"),trSel.trigger()],
  ["auto_breakeven",L("Breakeven automático","Auto-breakeven"),trSel.be()],
  ["breakeven_offset_bps",L("Margen de breakeven (pb)","Breakeven offset (bps)"),"text","10"],
  ["trailing",L("Trailing % (0 = desactivado)","Trailing % (0 = off)"),"text","1.5"],
  ["on_unsupported",L("Si el exchange no lo admite","If the exchange doesn't support it"),trSel.unsup()]];
}
function trStyleOut(o) {
 if (o.auto_breakeven != null) o.auto_breakeven = Number(o.auto_breakeven);
 if (o.trailing != null) o.trailing = Number(o.trailing) === 0 ? false : {callback_pct:o.trailing};
 return o;
}

function trLimitRiskText() {
 const n = (state && state.config && state.config.watch_interval) || 30;
 return L(
   "Riesgo conocido: una entrada límite ejecutada puede quedar sin stop loss durante hasta " + n + " s (un ciclo de vigilancia), hasta que el puente coloque el SL. Las entradas de mercado reciben el SL de inmediato. Si el puente está detenido o falla, el tiempo puede ser mayor.",
   "Known risk: a filled limit entry can be without a stop loss for up to " + n + " s (one watch cycle), until the bridge places the SL. Market entries get their SL immediately. If the bridge is stopped or fails, this can take longer.");
}
function trLimitRisk(id, prefix) {
 const n = el("p", {id, class:"limit-risk", role:"note"});
 n.dataset.prefix = prefix || "";
 n.textContent = (prefix || "") + trLimitRiskText();
 return n;
}
function trShow(n, on) { n.classList.toggle("hidden", !on); }
function trUpdateRiskWarnings() {
 for (const n of document.querySelectorAll(".limit-risk")) {
   const prefix = n.id === "tr-copy-risk"
     ? L("Antes de activar o guardar Copy Trading o espejos: ", "Before enabling or saving Copy Trading or mirrors: ")
     : n.id === "tr-profile-risk"
     ? L("Tus seguidores también copian las entradas límite. ", "Your followers also copy limit entries. ")
     : n.id === "import-copy-risk"
     ? L("Esta configuración activa Copy Trading o espejos. Antes de importarla: ", "This configuration enables Copy Trading or mirrors. Before importing it: ")
     : "";
   const text = prefix + trLimitRiskText();
   if (n.textContent !== text) n.textContent = text;
 }
}

function trProfiles(c) {
 const all = c.trading_profiles || {};
 const key = trDraft.pkey ?? (Object.keys(all)[0] || c.agent_id || "");
 const p = trClone(all[key] || {});
 if (p.trailing !== undefined) p.trailing = p.trailing ? p.trailing.callback_pct : "0";
 const [keyL,keyC] = trField("tr-pkey", L("Trader (ag_…) o estrategia (servicio_…)","Trader (ag_…) or strategy (servicio_…)"), key, null, "ag_...");
 keyC.addEventListener("change", () => { const v = keyC.value.trim(); if (v !== key && all[v]) { trDraft.pkey = v; trRender(); } });
 const picks = el("div", {class:"tr-pick"}, Object.keys(all).map(k => trButton("tr-pick-"+k, k, async () => { trDraft.pkey=k; trRender(); }, k===key ? "primary" : "secondary")));
 const f = trForm("tr-p", [...trStyleDefs("entry_type"), ["tp_split",L("Reparto de take profits (%)","Take-profit split (%)"),"list","50,30,20"],
   ["risk_pct",L("Riesgo por operación (%)","Risk per trade (%)"),"text","1"],
   ["sl_mode",L("Tipo de stop (Binance/KuCoin Futuros)","Stop type (Binance/KuCoin Futures)"),[["reduce_only","Reduce-only"],["close_position","closePosition"]]]], p, L("Sin definir","Not set"));
 const save = async next => { await api("/api/trading-profiles", {trading_profiles:next}); };
 return trPanel(L("Perfiles de trading","Trading profiles"),
  L("Valores por defecto de cada trader o estrategia. Lo que indiques en una orden tiene prioridad, el perfil del trader pesa más que el de la estrategia y los topes de cada cuenta siempre se respetan.",
    "Defaults for each trader or strategy. Anything set on an order wins, the trader's profile beats the strategy's, and each account's caps always apply."),
  picks, keyL, f.box,
  trLimitRisk("tr-profile-risk", L("Tus seguidores también copian las entradas límite. ", "Your followers also copy limit entries. ")), el("div", {class:"tr-actions"}, [
   trButton("tr-psave", L("Guardar perfil","Save profile"), async () => {
     const k = keyC.value.trim(); trDraft.pkey = k;
     await save({...all, [k]:trStyleOut(f.read())}); await trSaved(L("Perfil guardado.","Profile saved."));
   }, "primary"),
   trButton("tr-pnew", L("Nuevo","New"), async () => { trDraft.pkey=""; trRender(); }),
   ...(all[key] ? [trButton("tr-pdel", L("Eliminar","Delete"), async () => { const n={...all}; delete n[key]; delete trDraft.pkey; await save(n); await trSaved(L("Perfil eliminado.","Profile deleted.")); }, "link")] : [])
  ]));
}

function trAccounts(c) {
 const out = [];
 for (const [k,v] of Object.entries((c.copy_trading || {}).strategies || {})) out.push({id:"copy:"+k, copy:true, name:"Copy · "+k, v, path:x => x.copy_trading.strategies[k]});
 for (const [s,sub] of Object.entries(c.subaccounts || {})) {
   out.push({id:"sub:"+s, sub:true, name:L("Subcuenta","Subaccount")+" · "+(sub.label || s), v:sub, path:x => x.subaccounts[s]});
   for (const [k,v] of Object.entries(sub.mirror_strategies || {})) out.push({id:"m:"+s+":"+k, name:L("Espejo","Mirror")+" · "+s+" ← "+k, v, path:x => x.subaccounts[s].mirror_strategies[k]});
 }
 return out;
}
function trGuards(c) {
 const accts = trAccounts(c);
 const title = L("Protecciones por cuenta","Per-account protections");
 const desc = L("Reglas de esta computadora para cada estrategia copiada, espejo o subcuenta. Solo pueden endurecer lo que envía el líder.",
                "Rules on this computer for each copied strategy, mirror or subaccount. They can only tighten what the leader sends.");
 if (!accts.length) return trPanel(title, desc, el("p", {text:L("Primero configura una subcuenta o Copy Trading más abajo.","Set up a subaccount or Copy Trading below first.")}));
 const a = accts.find(x => x.id === trDraft.acct) || accts[0];
 const [selL,sel] = trField("tr-acct", L("Cuenta","Account"), a.id, accts.map(x => [x.id,x.name]));
 sel.addEventListener("change", () => { trDraft.acct = sel.value; trRender(); });
 const only = (v,n) => [[v, L("Solo ","Only ")+n]];
 const defs = [["require_stop_loss",L("Exigir stop loss","Require stop loss"),"bool"],
  ["allow_stop_loosening",L("Permitir alejar el stop","Allow widening the stop"),"bool"],
  ["allowed_margin_modes",L("Modo de margen","Margin mode"),[...only("isolated",L("aislado","isolated")),...only("cross",L("cruzado","cross"))]],
  ["allowed_trigger_types",L("Precio de disparo","Trigger price"),[...only("mark","mark"),...only("last","last"),...only("index","index")]],
  ["allowed_entry_types",L("Tipo de entrada","Entry type"),[...only("MARKET","MARKET"),...only("LIMIT","LIMIT")]],
  ["breakeven_after_tp",L("Forzar breakeven tras","Force breakeven after"),[1,2,3,4].map(n => [String(n),"TP"+n])],
  ["max_trailing_pct",L("Trailing máximo (%)","Max trailing (%)"),"num","2"],
  ["fallback_trailing_pct",L("Trailing si el líder no pone (%)","Trailing when leader sets none (%)"),"num","1.5"],
  ["max_entry_deviation_pct",L("Deslizamiento máx. (%)","Max slippage (%)"),"num",a.sub ? "1" : "0.5"],
  ["slippage_policy",L("Si se supera el deslizamiento","When slippage is exceeded"),[["skip",L("Omitir la entrada","Skip the entry")],["limit",L("Convertir en límite","Convert to limit")]]],
  ["slippage_limit_tolerance_pct",L("Tolerancia del límite (%)","Limit tolerance (%)"),"num","0"],
  ["slippage_limit_ttl_s",L("Vigencia del límite (s)","Limit lifetime (s)"),"int","300"],
  ["max_risk_pct",L("Riesgo máximo (%)","Max risk (%)"),"num","3"]];
 if (a.sub) defs.unshift(["managed_trades",L("Gestionar todas las órdenes","Manage every order"),"bool"]);
 else defs.push(["sizing_mode",L("Cálculo del tamaño","Position sizing"),[["mirror_leader",L("Copiar el tamaño del líder","Mirror the leader's size")],["risk_pct",L("Riesgo %","Risk %")],["equity_pct",L("Capital %","Equity %")]]],
   ["max_leverage",L("Apalancamiento máximo","Max leverage"),"int","5"], ["max_notional_usdt",L("Importe máximo (USDT)","Max notional (USDT)"),"num","5000"]);
 if (a.copy) defs.push(["public_stats_log",L("Registro público del líder","Leader's public log"),"text","plog_…"],
   ["public_confirm",L("Confirmar públicamente mis ejecuciones","Publicly confirm my fills"),"bool"]);
 const save = cfgNew => a.copy ? api("/api/copy-trading", {copy_trading:cfgNew.copy_trading}) : api("/api/subaccounts", {subaccounts:cfgNew.subaccounts});
 const f = trForm("tr-g", defs, a.v, L("Por defecto","Default"));
 return trPanel(title, desc, selL, f.box,
  el("p", {class:"hint", text:L("Por defecto se exige stop loss. En copias y espejos no se permite alejar el stop.","By default a stop loss is required, and copied or mirrored stops cannot be widened.")}),
  el("div", {class:"tr-actions"}, [trButton("tr-gsave", L("Guardar protecciones","Save protections"), async () => {
    const n = trClone(state.config), o = a.path(n), got = f.read();
    for (const [k] of defs) {
      if (got[k] === undefined) { if (k !== "sizing_mode") delete o[k]; }
      else o[k] = k.startsWith("allowed_") ? [got[k]] : k === "breakeven_after_tp" ? Number(got[k]) : got[k];
    }
    await save(n); await trSaved(L("Protecciones guardadas.","Protections saved."));
  }, "primary")]));
}

function trBuilder(c) {
 const d = trDraft.order || (trDraft.order = {action:"open", side:"BUY", trader:c.agent_id || "", venue:"binance_futures", ttl:"30"});
 const A = trActions(), act = d.action;
 const head = trForm("tr-o", [["action",L("Acción","Action"),Object.entries(A)], ["venue","Exchange",Object.entries(trVenues)]], d, null);
 head.ctl.action.addEventListener("change", () => { keep(); trDraft.order = {action:head.ctl.action.value, side:"BUY", trader:d.trader, strategy:d.strategy, venue:d.venue, ref:d.ref}; trRender(); });
 const who = trForm("tr-w", [["trader",L("Perfil del trader (opcional)","Trader profile (optional)"),"text","ag_..."], ["strategy",L("Perfil de la estrategia (opcional)","Strategy profile (optional)"),"text","servicio_..."]], d, "");
 const ref = ["ref",L("request_id de la orden original","Original order's request_id"),"text","trade_001"];
 const sym = ["symbol",L("Símbolo","Symbol"),"text","BTCUSDT"], px = ["price",L("Precio","Price"),"text","100000"];
 const sl = ["stop_loss","Stop loss","text","98000"], tp = ["take_profits",L("Take profits (precio:%, …)","Take profits (price:%, …)"),"text","102000:50,104000:50"];
 const defs = {
  open:[sym, ["side",L("Lado","Side"),["BUY","SELL"]], px, ["entry_price",L("Precio de referencia (mercado)","Reference price (market)"),"text","100000"], sl, tp,
        ["risk_pct",L("Riesgo (%)","Risk (%)"),"text","1"], ["equity_pct",L("o capital (%)","or equity (%)"),"text","10"], ["quantity",L("o cantidad (orden directa)","or quantity (direct order)"),"text","0.01"]],
  close:[ref, sym, ["close_pct",L("% a cerrar","% to close"),"text","100"]], cancel_entry:[ref, sym],
  modify_entry:[ref, sym, px, ["time_in_force","Time in force",trSel.tif], ["post_only","Post-only","bool"], sl, tp],
  move_stop:[ref, sym, ["stop_loss",L("Nuevo stop (precio o breakeven)","New stop (price or breakeven)"),"text","breakeven"]],
  modify_tp:[ref, sym, ["tp_index",L("Nº de TP","TP number"),"int","2"], px, ["take_profits",L("o lista completa","or full list"),"text","104000:60,106000:40"]],
  set_trailing:[ref, sym, ["trailing",L("Trailing % (0 = quitar)","Trailing % (0 = remove)"),"text","1"], ["activation_price",L("Precio de activación","Activation price"),"text","103000"]]
 }[act];
 const main = trForm("tr-o", defs, d, "—");
 const style = trForm("tr-o", trStyleDefs("type"), d, L("Según perfil","From profile"));
 if (act === "open" && (d.ttl == null || d.ttl === "")) d.ttl = "30";
 const exp = trForm("tr-o", [["ttl",act === "open" ? L("Válida durante (minutos, obligatorio)","Valid for (minutes, required)") : L("Válida durante (minutos)","Valid for (minutes)"),"int",
   act === "open" ? "30" : L("sin vencimiento","no expiry")]], d, "");
 const expiryHint = act === "open" ? el("p", {id:"tr-expiry-hint", class:"hint", text:L(
   "Toda entrada nueva vence. Por defecto tiene 30 minutos; si el puente no la envía antes, no se abrirá. Una orden límite GTC ya enviada al exchange sigue pendiente hasta ejecutarse o cancelarse.",
   "Every new entry expires. The default is 30 minutes; if the bridge has not sent it by then, it will not open. A GTC limit order already sent to the exchange remains pending until filled or cancelled.")}) : el("span");
 const risk = trLimitRisk("tr-order-risk");
 const profileFor = k => { const all = c.trading_profiles || {}, name = who.ctl[k].value.trim(); return Object.prototype.hasOwnProperty.call(all, name) ? all[name] : {}; };
 const updateRisk = () => {
   let limit = act === "modify_entry";
   if (act === "open") {
     let type = style.ctl.type.value || profileFor("trader").entry_type || profileFor("strategy").entry_type || "";
     if (!type) type = main.ctl.price.value.trim() ? "LIMIT" : "MARKET";
     limit = type === "LIMIT";
   }
   trShow(risk, limit);
 };
 const forms = [head, who, main, exp].concat(act === "open" ? [style] : []);
 function keep() { for (const f of forms) for (const [k,n] of Object.entries(f.ctl)) d[k] = n.value; }
 const stale = () => {
   updateRisk();
   if (out.childNodes && out.childNodes.length) out.replaceChildren();
 };
 for (const f of [who, main, exp].concat(act === "open" ? [style] : [])) {
   f.box.addEventListener("input", stale);
   f.box.addEventListener("change", stale);
 }
 head.ctl.venue.addEventListener("change", stale);
 updateRisk();
 const out = el("div", {id:"tr-out"});
 const go = trButton("tr-build", L("Generar registro","Build record"), async () => {
   keep(); out.replaceChildren();
   const {ttl, venue, action, ...rest} = {...head.read(), ...main.read(), ...exp.read(), ...(act === "open" ? style.read() : {})};
   const o = trStyleOut({action:act, ...rest});
   if (act === "open") {
     const minutes = ttl === undefined ? 30 : ttl;
     if (!Number.isInteger(minutes) || minutes <= 0) throw new Error(L("La validez debe ser un número entero de minutos mayor que cero.","Validity must be a whole number of minutes greater than zero."));
     o.expires_at = Math.floor(Date.now()/1000) + minutes*60;
   } else if (ttl) o.expires_at = Math.floor(Date.now()/1000) + ttl*60;
   if (o.take_profits) o.take_profits = trList(o.take_profits).map(x => { const [price,pct] = x.split(":"); return pct ? {price,pct} : {price}; });
   if (o.activation_price && o.trailing) o.trailing.activation_price = o.activation_price;
   delete o.activation_price;
   const r = await api("/api/trades/compose", {order:o, adapter:venue, ...who.read()});
   out.append(el("pre", {class:"mono", id:"tr-record", text:r.record}),
     el("p", {class:"hint", text:r.length+"/"+r.max_length+L(" caracteres. Pega este texto como record en hifas, con objective=crear y un request_id nuevo."," characters. Paste this as the record on hifas, with objective=crear and a fresh request_id.")}));
   if (r.from_profile.length) out.append(el("p", {class:"account-line", text:L("Tomado del perfil: ","From profile: ")+r.from_profile.join(", ")}));
   if (r.event.action === "open" && r.event.type === "LIMIT") out.append(trLimitRisk("tr-record-risk"));
   for (const w of r.warnings) out.append(el("p", {class:"account-warning", text:L("No admitido en este exchange: ","Not supported on this exchange: ")+w}));
 }, "primary");
 return trPanel(L("Generador de órdenes","Order builder"),
  L("Crea el texto compacto para publicar en hifas. Aquí no se envía ninguna orden al exchange.","Creates the compact text to publish on hifas. No order is sent to the exchange from here."),
  head.box, ...(act === "open" ? [who.box] : []), main.box,
  ...(act === "open" ? [el("details", {open:true}, [el("summary", {text:L("Ajustes solo para esta orden","Overrides for this order")}), style.box])] : []),
  risk, exp.box, expiryHint, go, out);
}

function trTable() {
 const caps = trData.capabilities || {};
 if (!Object.keys(caps).length) return el("div");
 const rows = Object.entries(caps).map(([k,v]) => el("tr", {}, [trVenues[k], "MARKET / LIMIT ("+(v.tif || ["GTC","IOC","FOK"]).join(", ")+", post-only)",
   v.oco ? "OCO" : v.no_oco ? L("SL o TP (no ambos)","SL or TP (not both)") : L("Nativos reduce-only","Native reduce-only"), v.triggers.join(", "), v.margin_modes.join(", ") || "—",
   v.trailing ? v.trailing.join("–")+" %"+(v.trailing_activation ? L(", con activación",", activation price") : "") : "—"].map(x => el("td", {text:x}))));
 return trPanel(L("Soporte por exchange","Support per exchange"), "",
  el("div", {class:"table-wrap"}, [el("table", {}, [el("thead", {}, [el("tr", {}, ["Exchange",L("Entrada","Entry"),"SL/TP",L("Disparo","Trigger"),L("Margen","Margin"),"Trailing"].map(x => el("th", {text:x})))]), el("tbody", {}, rows)])]));
}
function trRenderList() {
 const box = $("tr-list"); if (!box) return;
 const st = {pending:L("pendiente","pending"), open:L("abierta","open"), closed:L("cerrada","closed"), cancelled:L("cancelada","cancelled"),
   rejected:L("rechazada","rejected"), uncertain:L("por confirmar","unconfirmed"), closing:L("cerrando","closing")};
 box.replaceChildren(...(trData.trades.length ? trData.trades.map(x => el("div", {class:"tr-item"}, [
   el("strong", {text:x.symbol+" "+x.side+" · "+(st[x.status] || x.status)+(x.simulated ? L(" (prueba)"," (test)") : "")}),
   el("div", {class:"mono", text:[x.trade_id, x.target, x.open_quantity+"/"+x.quantity+" @ "+x.entry, "SL "+(x.stop_loss || "—"),
     x.leverage ? x.leverage+"x" : "", x.margin_mode || "", x.trigger_type || ""].filter(Boolean).join(" · ")}),
   el("div", {class:"mono muted", text:x.orders.filter(o => o.state === "open").map(o => o.leg+" "+o.qty+" @ "+([o.price,o.tp,o.stop].filter(Boolean).join("/") || o.callback+"%")).join("  |  ")})
 ])) : [el("p", {class:"muted", text:L("Todavía no hay operaciones.","No trades yet.")})]));
}
// ---------- copy controls and leader mode ----------
let ccData = {copies:[], leader:{}, leader_running:false}, ccSig = "", ccOpen = null, ccSecret = null;
async function ccLoad() { try { ccData = await api("/api/copy-control"); ccRender(); } catch (_) {} }
const ccWhen = s => new Date(s*1000).toLocaleString(lang);
const ccWhy = r => ({daily_loss:L("pérdida diaria máxima","daily max loss"), daily_trades:L("máximo de operaciones del día","daily max trades"), manual:L("pausa manual","manual halt")})[r] || r;
async function ccAct(row, action, mode) {
 const body = {strategy:row.strategy, account:row.account, action};
 if (mode) body.mode = mode;
 await api("/api/copy-control", body);
 ccOpen = null; await ccLoad(); trLoad();
 notice(action === "stop" ? L("Copia detenida.","Copying stopped.") : L("Copia reanudada.","Copying resumed."));
}
async function ccLead(strategy, action, channel) {
 const r = await api("/api/leader/control", channel ? {strategy, action, channel} : {strategy, action});
 if (r.key) ccSecret = {strategy, text:r.key};
 if (r.bundle) ccSecret = {strategy, text:JSON.stringify({public_log:r.public_log || undefined, stats:r.stats, bundle:r.bundle}, null, 2)};
 ccSig = ""; await ccLoad();
}
function ccRow(row) {
 const id = row.strategy+"-"+row.account, st = row.stopped;
 const state_ = st ? (st.close_pending ? L("Detenida · cerrando posiciones","Stopped · closing positions") : L("Detenida","Stopped"))
   : row.halted ? L("Pausada por el líder: ","Halted by leader: ")+ccWhy(row.halted.reason)+" → "+ccWhen(row.halted.until) : L("Copiando","Copying");
 const closeAll = () => trButton("cc-close-"+id, L("Detener y cerrar todas las posiciones copiadas","Stop and close all copied positions"), async () => {
   if (confirm(L("¿Cerrar a mercado todas las posiciones copiadas de esta estrategia?","Close every copied position of this strategy at market?"))) await ccAct(row, "stop", "close_all");
 }, "cc-danger");
 const btns = [];
 if (st) {
   if (!st.close_pending) btns.push(trButton("cc-resume-"+id, L("Reanudar","Resume"), () => ccAct(row, "resume"), "primary"));
   if (!st.close_pending && row.open) btns.push(closeAll());
 } else if (ccOpen === id) {
   btns.push(trButton("cc-new-"+id, L("Detener solo entradas nuevas (seguir gestionando las abiertas)","Stop new entries only (keep managing open trades)"), () => ccAct(row, "stop", "new_entries"), "cc-danger"),
     closeAll(), trButton("cc-cancel-"+id, L("Cancelar","Cancel"), async () => { ccOpen = null; ccRender(); }));
 } else btns.push(trButton("cc-stop-"+id, L("Dejar de copiar","Stop copying"), async () => { ccOpen = id; ccRender(); }, "cc-danger"));
 return el("div", {class:"cc-row"+(st ? " off" : "")}, [el("div", {}, [el("b", {text:row.strategy+(row.account === "follower_self" ? "" : " → "+row.account)}),
   el("p", {class:"hint", text:state_+" · "+L("abiertas: ","open: ")+row.open})]), el("div", {class:"tr-actions"}, btns)]);
}
function ccLeadRow(s, r) {
 const names = {stream:L("en tiempo real","real time"), poll:L("consulta periódica","polling"), error:L("con error","error"), starting:"…"};
 const info = [r.halted ? L("Pausada: ","Halted: ")+ccWhy(r.halted.reason)+" → "+ccWhen(r.halted.until) : ccData.leader_running ? L("Activa","Active") : L("Inicia la vigilancia real para publicar","Start live watching to publish"),
   L("hoy: ","today: ")+r.trades_today+L(" op. · "," trades · ")+r.pnl_today_pct+"%"];
 if (r.watch && r.transport) info.push(names[r.transport] || r.transport);
 if (r.queued) info.push(L("en cola: ","queued: ")+r.queued);
 if (r.signals.length) info.push(r.execute_on_leader ? L("señales también en tu cuenta","signals also on your account") : L("señales solo para seguidores","signals for followers only"));
 if (r.public_log) info.push(r.public_log);
 const btns = [r.halted ? (r.halted.reason === "manual" ? trButton("ld-resume-"+s, L("Reanudar","Resume"), () => ccLead(s,"resume"), "primary") : null)
   : trButton("ld-halt-"+s, L("Pausar hasta mañana","Halt until tomorrow"), () => ccLead(s,"halt"), "cc-danger")].filter(Boolean);
 for (const ch of r.signals) btns.push(trButton("ld-key-"+ch+"-"+s, (r.keys_set.includes(ch) ? L("Cambiar clave ","Rotate key ") : L("Crear clave ","Create key "))+(ch === "api" ? "API" : "TradingView"), () => ccLead(s,"rotate_key",ch)));
 if (r.stats) btns.push(trButton("ld-stats-"+s, L("Ver historial firmado","Show signed history"), () => ccLead(s,"stats")));
 const kids = [el("div", {}, [el("b", {text:L("Líder · ","Leader · ")+s}), el("p", {class:"hint", text:info.join(" · ")})]), el("div", {class:"tr-actions"}, btns)];
 if (ccSecret && ccSecret.strategy === s) kids.push(el("pre", {id:"ld-out", class:"cc-out", text:ccSecret.text}),
   trButton("ld-hide", L("Ocultar","Hide"), async () => { ccSecret = null; ccRender(); }, "link"));
 return el("div", {class:"cc-row"+(r.halted ? " off" : "")}, kids);
}
function ccRender() {
 const root = $("cc-root");
 if (!root) return;
 const sig = JSON.stringify([lang, ccData, ccOpen, ccSecret]);
 if (sig === ccSig) return;
 ccSig = sig;
 const rows = [...ccData.copies.map(ccRow), ...Object.entries(ccData.leader).map(([s,r]) => ccLeadRow(s,r))];
 root.replaceChildren(...(rows.length ? [trPanel(L("Control de copia","Copy controls"),
   L("Se aplica al instante y no pausa el resto del puente.","Applies immediately and does not pause the rest of the bridge."), ...rows)] : []));
}
function ccLeader(c) {
 const lead = c.leader || {}, all = lead.strategies || {};
 const key = trDraft.lkey ?? (Object.keys(all)[0] || "");
 const v = trClone(all[key] || {});
 const chans = v.signals || [];
 v.api = chans.includes("api"); v.tradingview = chans.includes("tradingview");
 const pubId = typeof v.public_stats === "string" ? v.public_stats : null;
 if (pubId) v.public_stats = true;
 const [keyL,keyC] = trField("ld-key", L("Estrategia (servicio_…)","Strategy (servicio_…)"), key, null, "servicio_mi_estrategia");
 keyC.addEventListener("change", () => { const k = keyC.value.trim(); if (k !== key && all[k]) { trDraft.lkey = k; trRender(); } });
 const picks = el("div", {class:"tr-pick"}, Object.keys(all).map(k => trButton("ld-pick-"+k, k, async () => { trDraft.lkey=k; trRender(); }, k===key ? "primary" : "secondary")));
 const svcs = Object.entries(c.service_adapters || {}).filter(([s,o]) => trVenues[o.adapter] && c.services.includes(s)).map(([s,o]) => [s, trVenues[o.adapter]+" · "+s]);
 const defs = [["service",L("Cuenta de exchange","Exchange account"),svcs],
  ["watch",L("Copiar mis operaciones manuales","Auto-copy my manual trades"),"bool"],
  ["tradingview",L("Recibir alertas de TradingView","Accept TradingView alerts"),"bool"],
  ["api",L("Recibir señales de mi app (API local)","Accept signals from my app (local API)"),"bool"],
  ["execute_on_leader",L("Ejecutar señales en mi cuenta (por defecto: sí)","Execute signals on my account (default: yes)"),"bool"],
  ["publish_without_stop",L("Publicar operaciones sin stop loss (por defecto: no)","Publish trades without stop loss (default: no)"),"bool"],
  ["daily_max_loss_pct",L("Pérdida diaria máxima (%)","Daily max loss (%)"),"num","3"],
  ["daily_max_trades",L("Máx. operaciones por día","Max trades per day"),"int","5"],
  ["day_utc_offset_min",L("Zona del día (min respecto a UTC)","Day timezone (minutes from UTC)"),"int","-300"],
  ["group_window_s",L("Espera para detectar SL/TP (s)","Wait for SL/TP (s)"),"int","10"],
  ["default_risk_pct",L("Riesgo por defecto en señales (%)","Default risk for signals (%)"),"num","1"],
  ["public_stats",L("Publicar historial público y permanente","Publish a public, permanent record"),"bool"],
  ["stats_key",L("Clave HEL de estadísticas","HEL stats key"),"text","servicio_stats"]];
 const f = trForm("ld", defs, v, L("Por defecto","Default"));
 const save = next => api("/api/leader", {leader:Object.keys(next.strategies).length ? next : null});
 return trPanel(L("Modo líder","Leader mode"),
  L("Publica automáticamente lo que operas en tu exchange o las señales de tu estrategia. Requiere la clave del agente de hifas y la vigilancia real activa. HEL solo registra y reparte las órdenes; las estrategias corren fuera de HEL.",
    "Automatically publishes what you trade on your exchange or your strategy's signals. Needs the hifas agent key and live watching. HEL only records and distributes orders; strategies run outside HEL."),
  picks, keyL, f.box,
  el("p", {class:"hint", text:L("API local: http://127.0.0.1:"+(lead.signal_port || 8788)+"/v1/signals/<estrategia>. TradingView: puerto "+(lead.tradingview_port || 8789)+", ruta /tv/<estrategia>, a través de tu propio túnel HTTPS. Ver docs/LEADER_AUTOMATION.md.",
    "Local API: http://127.0.0.1:"+(lead.signal_port || 8788)+"/v1/signals/<strategy>. TradingView: port "+(lead.tradingview_port || 8789)+", path /tv/<strategy>, through your own HTTPS tunnel. See docs/LEADER_AUTOMATION.md.")}),
  el("div", {class:"tr-actions"}, [
   trButton("ld-save", L("Guardar estrategia","Save strategy"), async () => {
     const k = keyC.value.trim(), got = f.read(), o = trClone(all[k] || {}), next = trClone(lead);
     for (const [d] of defs) { if (got[d] === undefined) delete o[d]; else o[d] = got[d]; }
     if (pubId && o.public_stats) o.public_stats = pubId;
     o.signals = ["api","tradingview"].filter(x => o[x]); delete o.api; delete o.tradingview;
     if (o.signals.includes("tradingview") && !next.tradingview_port) next.tradingview_port = 8789;
     next.strategies = {...(next.strategies || {}), [k]:o};
     trDraft.lkey = k; await save(next); await trSaved(L("Estrategia guardada.","Strategy saved."));
   }, "primary"),
   trButton("ld-new", L("Nueva","New"), async () => { trDraft.lkey=""; trRender(); }),
   ...(all[key] ? [trButton("ld-del", L("Eliminar","Delete"), async () => { const n = trClone(lead); delete n.strategies[key]; delete trDraft.lkey; await save(n); await trSaved(L("Estrategia eliminada.","Strategy deleted.")); }, "link")] : [])]));
}

async function trLoad() {
 trLast = Date.now();
 try { const d = await api("/api/trades"); const had = Object.keys(trData.capabilities).length; trData = d;
   if (!had && $("tr-caps")) $("tr-caps").replaceChildren(trTable()); trRenderList(); } catch (_) {}
 await ccLoad();
}
function trRender() {
 const c = state.config;
 ccSig = "";
 $("trading-root").replaceChildren(el("div", {id:"cc-root"}),
   trPanel(L("Operaciones","Trades"), L("El puente revisa las ejecuciones en cada ciclo de vigilancia. Deja la vigilancia activa y usa un intervalo corto (10 s).","The bridge checks fills on every watch cycle. Keep watching on with a short interval (10 s)."), el("div", {id:"tr-list"})),
   trProfiles(c), trGuards(c), trBuilder(c), ccLeader(c), el("div", {id:"tr-caps"}, [trTable()]));
 ccRender();
 if (tab === "trading") ccLoad();
 trRenderList();
 trUpdateRiskWarnings();
}

function trImportUsesCopy() {
 try {
   const c = JSON.parse($("import-json").value || "null");
   if (!c || typeof c !== "object") return false;
   if (c.copy_trading) return true;
   return Object.values(c.subaccounts || {}).some(s => s && s.mirror_strategies && Object.keys(s.mirror_strategies).length > 0);
 } catch (_) { return false; }
}
function trSyncImportRisk() {
 const n = $("import-copy-risk");
 if (n) { trShow(n, trImportUsesCopy()); trUpdateRiskWarnings(); }
}


const trStatic = {"sub-title":["Subcuentas, roles y Copy Trading","Subaccounts, roles & Copy Trading"],
 "sub-desc":["Asigna roles por subcuenta, configura límites de frecuencia o activa el modo seguidor sin custodia.","Assign per-subaccount roles, set rate limits, or enable non-custodial follower mode."],
 "lbl-owner":["Agente propietario","Owner agent"], "lbl-rl-scope":["Límite de frecuencia","Rate limit"],
 "lbl-rl-min":["Máx/min","Max/min"], "lbl-rl-hr":["Máx/hora","Max/hour"],
 "lbl-subaccounts":["Subcuentas y permisos (JSON)","Subaccounts & permissions (JSON)"], "lbl-copy-trading":["Modo seguidor · Copy Trading (JSON)","Follower mode · Copy Trading (JSON)"],
 "save-subaccounts":["Guardar subcuentas","Save subaccounts"], "save-copy-trading":["Guardar Copy Trading","Save Copy Trading"],
 "export-hifas-acl":["Exportar ACL para hifas","Export hifas ACL"], "lbl-sub-creds":["Credenciales por subcuenta (.env aislado)","Per-subaccount credentials (isolated .env)"],
 "save-sub-cred":["Guardar llave","Save key"], "trade-title":["Trading y Copy Trading","Trading & Copy Trading"],
 "trade-desc":["Stop loss, take profits y trailing colocados en el exchange. Si el stop no se puede colocar, la posición se cierra de inmediato.","Stop loss, take profits and trailing placed on the exchange. If the stop can't be placed, the position is closed immediately."]};
function syncTradingUI() {
 if (!state || !state.config) return;
 const c = state.config;
 trUpdateRiskWarnings();
 const sig = JSON.stringify([lang, c.agent_id, c.copy_trading, c.subaccounts, c.owner_agent_id, c.trading_profiles, c.rate_limit_scope, c.leader]);
 if (tab === "trading" && Date.now() - trLast > 10000) trLoad();
 if (sig === trSig) return;
 trSig = sig;
 trTranslateLabels();
 for (const [id,v] of Object.entries(trStatic)) $(id).textContent = L(...v);
 $("rate_limit_scope").options[0].textContent = L("Por subcuenta","Per subaccount");
 $("owner_agent_id").value = c.owner_agent_id || "";
 $("rate_limit_scope").value = c.rate_limit_scope || (c.subaccounts ? "per_subaccount" : "global");
 $("max_writes_per_minute").value = c.max_writes_per_minute ?? 3;
 $("max_writes_per_hour").value = c.max_writes_per_hour ?? 10;
 $("subaccounts-json").value = JSON.stringify(c.subaccounts || {}, null, 2);
 $("copy-trading-json").value = c.copy_trading ? JSON.stringify(c.copy_trading, null, 2) : "";
 trRender();
 trSyncImportRisk();
}
$("import-json").addEventListener("input", trSyncImportRisk);
$("import-json").addEventListener("change", trSyncImportRisk);
const trOn = (id, fn) => $(id).addEventListener("click", () => perform(fn));
trOn("save-subaccounts", async () => {
 const subs = JSON.parse($("subaccounts-json").value.trim() || "{}");
 await api("/api/subaccounts", {owner_agent_id:$("owner_agent_id").value.trim() || null, rate_limit_scope:$("rate_limit_scope").value,
   max_writes_per_minute:Number($("max_writes_per_minute").value), max_writes_per_hour:Number($("max_writes_per_hour").value),
   subaccounts:Object.keys(subs).length ? subs : null});
 await trSaved(L("Subcuentas guardadas.","Subaccounts saved."));
});
trOn("save-copy-trading", async () => {
 const raw = $("copy-trading-json").value.trim();
 await api("/api/copy-trading", {copy_trading:raw ? JSON.parse(raw) : null});
 await trSaved(L("Copy Trading guardado.","Copy Trading saved."));
});
trOn("save-sub-cred", async () => {
 const prefix = $("sub-cred-prefix").value.trim().toUpperCase(), kind = $("sub-cred-kind").value;
 const key = $("sub-cred-key").value.trim(), secret = $("sub-cred-secret").value.trim();
 if (!prefix || !key || !secret) throw new Error(L("Completa prefijo, API Key y API Secret.","Fill prefix, API Key and API Secret."));
 const pass = $("sub-cred-pass").value;
 if (kind.startsWith("kucoin") && !pass) throw new Error(L("KuCoin requiere la passphrase.","KuCoin requires the passphrase."));
 await api("/api/secret", {name:"subaccount:"+prefix+":"+kind+":key", value:key});
 await api("/api/secret", {name:"subaccount:"+prefix+":"+kind+":secret", value:secret});
 if (kind.startsWith("kucoin")) await api("/api/secret", {name:"subaccount:"+prefix+":"+kind+":passphrase", value:pass});
 $("sub-cred-key").value = ""; $("sub-cred-secret").value = ""; $("sub-cred-pass").value = "";
 notice(L("Credenciales de subcuenta guardadas en .env.","Subaccount credentials saved to .env."));
});
trOn("export-hifas-acl", async () => {
 const out = $("acl-export-out");
 out.textContent = JSON.stringify(await api("/api/hifas-acl-export"), null, 2);
 out.classList.remove("hidden");
});
