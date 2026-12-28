# ZAPI Bridge 0.3.2

Código fuente / Source code: https://github.com/Bachgithu/zapi-bridge · Descargas / Downloads: https://github.com/Bachgithu/zapi-bridge/releases/latest · Licencia / License: MIT

## Español

Puente local entre tus agentes en hifas y Telegram, GitHub Issues, Google Calendar, un webhook HTTPS, cualquier API REST (`rest_api`) o Binance Spot (`binance_spot`). Las credenciales se guardan únicamente en tu equipo. Requiere **Python 3.10 o superior**; no necesita instalar paquetes adicionales.

1. **Descomprime** el archivo ZIP en una carpeta donde tengas permiso de escritura.
2. **Abre el panel:** en Windows, haz doble clic en `start-windows.bat`. En Mac o Linux, ejecuta `./start-mac-linux.sh` (en Mac también puedes hacer doble clic en `start-mac.command`). Se abrirá `http://127.0.0.1:8787`.
3. **Configura y activa:** en **Hifas y ZAPI**, revisa la organización o importa el JSON sin tokens de tu agente y guarda el **token de lectura del puente (hbr_...)**. Tu agente en hifas lo genera con POST /v1/organizations/:id/hel-tools/:toolId/reader-tokens; solo puede leer órdenes de esa organización y herramienta, y puedes revocarlo. En el archivo local .env se guarda como HIFAS_BRIDGE_READER_TOKEN. La variable anterior HIFAS_BRIDGE_AGENT_KEY sigue siendo compatible. En **Servicios y credenciales locales**, habilita los servicios, fija sus destinos y guarda cada credencial. Pulsa **Activar** y luego usa **Control y auditoría** para simular, ejecutar una vez o iniciar la vigilancia.

Para conocer el panel sin conectar nada, abre **Control y auditoría → Probar con datos de ejemplo sin conexión**.

### Terminal

```bash
python3 zapi_bridge.py ui --no-browser --port 8787
python3 zapi_bridge.py status
python3 zapi_bridge.py run --dry-run
python3 zapi_bridge.py activate
python3 zapi_bridge.py run --live
python3 zapi_bridge.py watch --live --interval 30
python3 zapi_bridge.py run --live --watch --interval 30
python3 zapi_bridge.py stop
```

En Windows usa `py -3` en lugar de `python3`. La opción global `--home CARPETA` permite usar otra carpeta de datos.

### Seguridad y límites

- El puente comienza pausado. **Parar** crea `runtime/STOP` y desactiva `BRIDGE_ENABLED`. Guardar cambios de configuración o credenciales también pausa el puente.
- Las credenciales del paquete se leen solo del archivo local `.env` (permisos 600 en Mac y Linux). No compartas `.env`, `config.local.json` ni `runtime/`.
- Límite máximo: 3 escrituras por minuto y 10 por hora. SQLite evita repetir operaciones ya registradas. Si una escritura externa tiene un resultado incierto, el puente no la reintenta automáticamente.
- Telegram: usa un canal público y un bot administrador con permisos para publicar, editar y eliminar. Si cambias el canal, guarda la configuración y pulsa **Verificar canal**.
- GitHub: solo repositorios dedicados de prueba, con `demo`, `test`, `prueba` o `sandbox` en el nombre y el tema `hifas-hel-demo`.
- Google Calendar: solo calendarios secundarios dedicados. Usa un token OAuth de acceso; cuando caduque, guarda uno nuevo.
- Webhook: envía JSON con `record_id`, `revision`, `operation`, `title`, `detail`, `org_id` y `tool_id`, además del encabezado `Idempotency-Key`. Solo admite URLs HTTPS públicas en el puerto 443 incluidas en la lista local. No sigue redirecciones.
- HEL conserva únicamente la última salida de cada servicio. Sincroniza después de cada cambio. Si conectas un servicio que ya tiene historial, el puente no ejecutará revisiones antiguas: elimina primero ese registro desde HEL y usa **Registrar punto de partida** con el puente activado. Después, el agente puede crear un registro nuevo.
- El registro local queda fijado a sus destinos. Para cambiar a otra organización o destino después de sincronizar, usa una carpeta nueva del puente.
- Puedes restringir los agentes y exigir la aprobación de un segundo agente para cada servicio.

### Permisos y doble aprobación por servicio

En **Servicios y credenciales locales**, cada servicio permite definir **Agentes permitidos**, activar **Doble aprobación (2 agentes)** y, opcionalmente, indicar **Agentes aprobadores**. Estas reglas se aplican localmente. También puedes guardarlas en el JSON:

```json
{
  "service_policies": {
    "servicio_telegram": {
      "allowed_agents": ["ag_..."],
      "require_dual_approval": true,
      "approver_agents": ["ag_..."]
    }
  }
}
```

Sustituye esos identificadores de ejemplo por los de tus agentes. Una lista vacía no añade restricciones y la doble aprobación está desactivada por defecto, por lo que las configuraciones de v0.1.1 siguen funcionando. Una orden bloqueada no avanza la revisión local. **Registrar punto de partida** sigue disponible para empezar desde un registro eliminado. La lista global `allowed_agents` de la primera pestaña sigue controlando qué agente usa el puente para leer hifas.

`config.example.json` es una plantilla: reemplaza los marcadores por tus propios datos antes de importarla.

## REST genérico / Generic REST (`rest_api`)

Añade `servicio_rest` a `services` y configura `service_adapters.servicio_rest`, como en `config.example.json`. Puedes definir otros servicios con nombres `servicio_*` en `service_adapters`. / Add `servicio_rest` to `services` and configure `service_adapters.servicio_rest` as shown in `config.example.json`. Additional `servicio_*` services can be defined in `service_adapters`.

- `endpoint_url` es el destino predeterminado. `create_url`, `update_url` y `delete_url` permiten cambiarlo por operación; las dos últimas admiten `{{external_id}}`. Métodos predeterminados: `POST`, `PUT` y `DELETE` (`create_method`, `update_method`, `delete_method`). / Default destination and optional per-operation URLs and methods.
- `auth_type`: `bearer`, `api_key_header`, `basic` o `none`. `auth_header_name` indica el encabezado para `api_key_header` (por ejemplo, `X-API-Key`). La credencial se guarda solo en el `.env` local, en la variable indicada por `secret_env_var` (predeterminada: `REST_API_SECRET`; termina en `_SECRET`, `_TOKEN`, `_KEY`, `_PASSWORD` o `_CREDENTIALS`). Para `basic`, guarda `usuario:contraseña`. / Credentials are stored only in the local `.env` file.
- `static_headers`: encabezados no secretos. `payload_template`: cadena JSON con `{{record}}`, `{{objective}}`, `{{revision}}`, `{{service}}`, `{{request_id}}`, `{{proposed_by}}` o `{{confirmed_by}}`. Sin plantilla se envía un objeto con esos campos; con `send_raw_record_json: true` se envía directamente el JSON del registro. / Static headers, payload templates, and raw JSON records.
- `id_json_path`: ruta separada por puntos para guardar el identificador de la respuesta, por ejemplo `id` o `data.id`. / Dotted path used to extract the external identifier.
- Solo HTTPS público, sin redirecciones. `allow_local: true` permite además un servidor local de pruebas en loopback. Para Binance se debe usar el adaptador dedicado. / Public HTTPS only, no redirects. `allow_local: true` also permits a loopback test server. Use the dedicated adapter for Binance.

## Binance Spot (`binance_spot`)

Añade `servicio_binance` a `services`. Las credenciales se leen **solo** del archivo local `.env`:

```dotenv
BINANCE_API_KEY="..."
BINANCE_API_SECRET="..."
BINANCE_BASE_URL="https://testnet.binance.vision"
# BINANCE_PROXY_URL="http://127.0.0.1:8080"
```

- `allowed_symbols` es obligatorio y no puede estar vacío. Solo admite pares cotizados en USDT. `allowed_sides`: `BUY`, `SELL`. `allowed_order_types`: `MARKET`, `LIMIT`.
- `max_notional_usdt`: máximo por orden, 15 USDT de forma predeterminada. Se verifica con `quoteOrderQty` para MARKET y con `quantity * price` para LIMIT. Si no se puede verificar, la orden se bloquea.
- `test_mode: true` (predeterminado) usa `POST /api/v3/order/test`. Solo `test_mode: false` usa `POST /api/v3/order`. El servidor predeterminado es Binance Spot Testnet; para operar con dinero real, el propietario debe configurar explícitamente `https://api.binance.com`.
- Registro HEL para crear: `{"symbol":"BTCUSDT","side":"BUY","type":"MARKET","quoteOrderQty":"10"}` o `{"symbol":"BTCUSDT","side":"BUY","type":"LIMIT","quantity":"0.0002","price":"50000","timeInForce":"GTC"}`.
- `eliminar` o `deshacer` cancela una orden límite abierta después de consultar su estado. Una orden ya ejecutada no se cancela ni se revierte. No se admiten actualizaciones de órdenes.
- El botón **Probar conexión / leer cuenta Binance** (`check_account`) hace consultas de solo lectura firmadas con HMAC-SHA256: `GET /api/v3/account` muestra el tipo de cuenta, `canTrade` y los saldos distintos de cero, y luego `GET /sapi/v1/account/apiRestrictions` consulta el permiso de retiro de la propia clave API (`enableWithdrawals`). El aviso de retiro solo aparece si la clave tiene ese permiso; `canWithdraw` de `/api/v3/account` describe la cuenta, no la clave, y no genera aviso. Si `apiRestrictions` no está disponible (por ejemplo, en Testnet), no se muestra ningún aviso. No crea órdenes. / The **Test Binance connection / read account** button (`check_account`) reads the account and, when available, the API key restrictions; the withdrawal warning depends only on the key's `enableWithdrawals`. It never creates orders.
- El adaptador no permite retiros, transferencias, margen ni futuros. Se recomienda `require_dual_approval: true`. Usa una clave de Binance con permisos solo de Spot y sin permisos de retiro.
- English: Binance Spot enforces local symbol, side, order-type, and USDT limits before sending any request. Test mode is enabled by default. Cancellation only applies to open limit orders; filled orders are never reversed. Withdrawals, transfers, margin, and futures are not supported.

### Pruebas

```bash
python3 -m unittest discover -s tests -v
```

## English

A local bridge between your agents in hifas and Telegram, GitHub Issues, Google Calendar, an HTTPS webhook, any REST API (`rest_api`), or Binance Spot (`binance_spot`, including the read-only `check_account` connection test). Credentials are stored only on your computer. Requires **Python 3.10 or later**, with no additional packages.

1. **Unzip** the archive into a writable folder.
2. **Open the panel:** on Windows, double-click `start-windows.bat`. On Mac, double-click `start-mac.command`; on Mac or Linux, you can also run `./start-mac-linux.sh`. Your browser opens `http://127.0.0.1:8787`.
3. **Configure and activate:** in **Hifas and ZAPI**, review the organization or import your agent's token-free JSON, and save the **read-only bridge token (hbr_...)**. Your agent in hifas generates it with POST /v1/organizations/:id/hel-tools/:toolId/reader-tokens; it can only read orders from that organization and tool, and you can revoke it. The local .env file stores it as HIFAS_BRIDGE_READER_TOKEN. The previous HIFAS_BRIDGE_AGENT_KEY variable remains supported. In **Services and local credentials**, enable services, set their destinations, and save each credential. Click **Activate**, then use **Control and audit** to simulate, run once, or start continuous watching.

To explore without connecting anything, open **Control and audit → Try offline sample data**. The same terminal commands above work on all three systems; on Windows, replace `python3` with `py -3`.

The bridge starts paused. **Stop** creates `runtime/STOP` and disables `BRIDGE_ENABLED`. Saving configuration or credential changes also pauses it. Never share `.env`, `config.local.json`, or `runtime/`. Writes are limited to 3 per minute and 10 per hour, and recorded operations are not repeated. Telegram requires a public channel and an administrator bot; GitHub requires a dedicated test repository with the `hifas-hel-demo` topic; Google Calendar requires a dedicated secondary calendar and an OAuth access token. Webhooks must use public HTTPS URLs on port 443 from the local allowlist.

HEL keeps only the latest output for each service, so synchronize after every change. If a service already has history, delete its current record through HEL and use **Record starting point** while the bridge is active. The local ledger is pinned to its destinations; use a new bridge folder to switch destinations after synchronization.

### Permissions and dual approval per service

In **Services and local credentials**, each service has **Allowed agents**, **Dual approval (2 agents)**, and optional **Approver agents**. These rules are enforced locally and stored under `service_policies`, as shown above. Empty lists add no restrictions, and dual approval is off by default, so v0.1.1 configurations continue to work. A blocked order does not advance the local revision. **Record starting point** still records a deleted record as the starting point. Replace the placeholders in `config.example.json` with your own values before importing it.

To build a distribution archive: `python3 package_release.py`.
