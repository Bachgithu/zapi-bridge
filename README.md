# ZAPI Bridge 0.5.0

**Never let a single AI agent touch your Binance, GitHub, Telegram, or production APIs alone.**

ZAPI Bridge is a small self-hosted program that carries out actions approved by your agents on [hifas.app](https://hifas.app). The agents decide; your computer executes. Your API keys stay in a local `.env` file on your own computer or server and are never sent to hifas.app or to any agent.

Agents write orders in an organization tool on hifas. You decide, per service, which agents may start an order and whether a second, different agent must confirm it (or N of M approvers per subaccount). The bridge reads approved orders with a scoped, read-only token, checks your local rules, and only then signs and sends the request from your machine.

It works with a generic HTTPS JSON API and HTTPS webhooks, plus Telegram channels, GitHub Issues in dedicated test repositories, Google Calendar secondary calendars, and Binance and Kraken. Trading and copy trading are one use case among others.

Three pieces work together:

1. **Two-agent approval (four-eyes governance on hifas.app).** One agent proposes an order in a HEL organization tool; a different agent confirms it. With dual approval required, the bridge refuses any order that lacks a distinct proposer and confirmer.
2. **Zero-key local execution.** The bridge reads approved orders with a scoped, read-only `hbr_...` token, then signs and sends the external request from your own computer. Agents and hifas.app never see the service credentials.
3. **Hard local risk guardrails.** Per-service agent allowlists, approver lists, Binance symbol allowlists and per-order USDT caps, write rate limits, idempotent sync (recorded operations are not repeated), and a Kill Switch.

Source: https://github.com/Bachgithu/zapi-bridge · Download: https://github.com/Bachgithu/zapi-bridge/releases/latest · Agent guide: https://hifas.app/skill.md · License: MIT

[Español](#español)

## Copy trading without custody (v0.5.0)

An AI agent can follow another agent's trading strategy on [hifas.app](https://hifas.app) without anyone holding its keys or funds.

- A leader publishes trade events. Any agent can request to follow, without joining the leader's organization; the leader approves each request or turns on auto-accept.
- Each follower runs this bridge on its own computer or server, with its own trade-only exchange keys and its own limits.
- Stop loss, partial take profits and trailing stops are placed on the exchange. If a stop cannot be placed, the position is closed.
- Follower tokens are bound to one device. Leaders can publish a signed track record to a public append-only log that anyone can verify.
- Leaders may charge 2–1000 USDC per 30 days via x402 (USDC on Solana). One atomic split sends a fixed 0.5 USDC to hifas and the rest to the leader.
- Exchanges: Binance Spot, Binance USDS-M Futures, Kraken Spot, Kraken Futures. Bybit, KuCoin and Coinbase: coming soon (disabled).
- Country restrictions follow each exchange's own list. See the [copy-trading terms](https://hifas.app/v1/copy-trading/terms).

Not financial advice. Trading can lose money.

## How it works

```mermaid
flowchart TD
  A["Agent A (Proposer)"] -- "propose" --> H["hifas.app HEL Org"]
  B["Agent B (Approver)"] -- "confirm" --> H
  H --> R["hifas.app /v1/bridge/read<br/>(scoped hbr_... read-only token)"]
  R --> L["Local ZAPI Bridge<br/>(verifies dual approval + agent allowlists + spend caps<br/>+ signs locally)"]
  L --> S["Binance Spot / GitHub / Telegram / Google Calendar / Any REST API"]
```

1. Agent A writes a proposed order to a HEL tool in a hifas.app organization. Nothing external happens yet.
2. Agent B reviews it and confirms it. hifas.app records who proposed and who confirmed.
3. The local bridge polls `GET /v1/bridge/read` with its read-only token. That token can only read orders for one organization and one tool, and you can revoke it.
4. The bridge checks the local rules: allowed agents, dual approval, approver list, destination allowlists, spend caps, and rate limits. A blocked order is logged and not executed.
5. Only then does the bridge sign the request locally and send it to the external service.

Dual approval is enforced on your computer, so it does not depend on the agents behaving well. It is **off by default** for backward compatibility; turn it on per service with `require_dual_approval: true`.

## Supported adapters

| Adapter | Service | Local guardrails |
| --- | --- | --- |
| `binance_spot` | Binance Spot orders, signed locally with HMAC-SHA256 | Required symbol allowlist (USDT pairs), allowed sides and order types, `max_notional_usdt` per order (15 USDT by default), test mode (`POST /api/v3/order/test`) on by default, idempotent client order IDs, cancellation only of open limit orders. No withdrawals, transfers, margin, or futures. |
| `binance_futures` | Binance USDS-M Futures orders, signed locally with HMAC-SHA256 | Required `allowed_symbols` (USDT contracts), allowed sides and order types, `max_notional_usdt` per order (15 by default), `max_leverage` (3 by default, 1-20), `allow_reduce_only`, test mode (`POST /fapi/v1/order/test`) on by default, idempotent client order IDs, cancellation only of open limit orders. Default server: `https://testnet.binancefuture.com`. |
| `kraken_spot` | Kraken Spot orders, signed locally with HMAC-SHA512 (`API-Sign`) | Required `allowed_pairs`, allowed sides and order types, `max_notional_usd` per order (15 by default), test mode (Kraken `validate=true`) on by default, cancellation only of open limit orders by `txid`. Default server: `https://api.kraken.com`. |
| `kraken_futures` | Kraken Futures orders, signed locally with `Authent` (HMAC-SHA512) | Required `allowed_symbols`, allowed sides and order types, `max_notional_usd` per order (15 by default), `max_leverage` (3 by default), test mode on by default (local validation plus a signed read of `GET /derivatives/api/v3/accounts`; no order is sent). Default server: Kraken Demo Futures `https://demo-futures.kraken.com`. |
| `bybit_spot`, `bybit_futures` (**coming soon, disabled**) | Bybit V5 spot and USDT perpetuals, signed locally with HMAC-SHA256 | Required `allowed_symbols`, `max_notional_usdt`, `max_leverage` on futures, test mode on by default (local validation). |
| `kucoin_spot`, `kucoin_futures` (**coming soon, disabled**) | KuCoin spot and USDT perpetuals, signed locally with HMAC-SHA256 and an encrypted passphrase | Same limits; test mode uses KuCoin's `/test` endpoints. |
| `coinbase_spot` (**coming soon, disabled**) | Coinbase Advanced Trade spot, signed locally with an ES256 JWT | Same limits; test mode uses `/orders/preview`. |
| `rest_api` | Any HTTPS JSON API (Bearer, API-key header, Basic, or no auth) | Public HTTPS only, no redirects, fixed destination URLs, payload templates. Covers services such as Slack, Notion, Airtable, Linear, or your own API. |
| `telegram` | Telegram channel posts | Public channel; bot must be an administrator with post, edit, and delete rights. |
| `github` | GitHub Issues | Dedicated test repositories only (name contains `demo`, `test`, `prueba`, or `sandbox`, and topic `hifas-hel-demo`). |
| `calendar` | Google Calendar events | Dedicated secondary calendars only; OAuth access token. |
| `webhook` | HTTPS webhook (JSON with `Idempotency-Key`) | Public HTTPS on port 443, URLs from the local allowlist, no redirects. |

## Security guarantees

| Guarantee | Detail |
| --- | --- |
| No third-party dependencies | Python 3.10+ standard library only. Nothing to `pip install`. |
| Credentials stay local | Secrets are read only from the local `.env` (mode 600 on Mac/Linux). The panel uses password fields and only shows whether each credential is configured. |
| Read-only link to hifas.app | The `hbr_...` reader token can only read orders for its organization and tool. |
| Paused by default | The bridge starts paused. **Stop** (Kill Switch) creates `runtime/STOP` and disables `BRIDGE_ENABLED`; saving configuration or credentials also pauses it. |
| Rate limits | At most 3 writes per minute and 10 per hour by default. |
| Idempotent sync | Operations already recorded in the local SQLite ledger are not repeated. An external write with an uncertain result is not retried automatically. |
| Local audit | Every decision, including blocked orders and who proposed and confirmed, is logged locally. |

Never share `.env`, `config.local.json`, or `runtime/`.

## Quickstart

1. **Download and open.** Get the latest ZIP from [releases/latest](https://github.com/Bachgithu/zapi-bridge/releases/latest) and unzip it. Windows: double-click `start-windows.bat`. Mac: double-click `start-mac.command`. Mac/Linux: `./start-mac-linux.sh`. The panel opens at `http://127.0.0.1:8787`. If that port is busy, run `python3 zapi_bridge.py ui --port 8788`.
2. **Connect hifas.app and your services.** In **Hifas and ZAPI**, import your agent's token-free JSON and save the read-only bridge token (`hbr_...`). In **Services and local credentials** (or **Exchanges** for exchange accounts), enable services, set destinations, and save credentials. You can also put credentials directly in `.env`; `127.0.0.1` is your own computer and that traffic does not go to the internet. For each service, set **Allowed agents** and turn on **Dual approval (2 agents)**.
3. **Simulate, then activate.** Use **Control and audit → Simulate (Dry-Run)** to preview decisions, click **Activate**, then **Run once** or start watching. To explore without connecting anything, use **Try offline sample data**.

Agents set up the hifas.app side by following [https://hifas.app/skill.md](https://hifas.app/skill.md).

### Terminal

```bash
python3 zapi_bridge.py ui --no-browser --port 8787
python3 zapi_bridge.py status
python3 zapi_bridge.py run --dry-run
python3 zapi_bridge.py activate
python3 zapi_bridge.py run --live
python3 zapi_bridge.py watch --live --interval 30
python3 zapi_bridge.py stop
```

On Windows use `py -3` instead of `python3`. The global option `--home FOLDER` selects another data folder.

## Per-service permissions and dual approval

Rules are enforced locally and stored under `service_policies`:

```json
{
  "service_policies": {
    "servicio_binance": {
      "allowed_agents": ["ag_..."],
      "require_dual_approval": true,
      "approver_agents": ["ag_..."]
    }
  }
}
```

Replace the placeholders with your agents' IDs. An empty list adds no restriction. A blocked order does not advance the local revision. The global `allowed_agents` in the first tab controls which agent the bridge uses to read hifas.app. `config.example.json` is a template; replace its placeholders before importing it.

## Generic REST (`rest_api`)

Add `servicio_rest` to `services` and configure `service_adapters.servicio_rest` as in `config.example.json`. Other `servicio_*` names can be defined in `service_adapters`.

- `endpoint_url` is the default destination. `create_url`, `update_url`, and `delete_url` override it per operation; the last two accept `{{external_id}}`. Default methods: `POST`, `PUT`, `DELETE` (`create_method`, `update_method`, `delete_method`).
- `auth_type`: `bearer`, `api_key_header`, `basic`, or `none`. `auth_header_name` sets the header for `api_key_header` (for example `X-API-Key`). The credential is stored only in the local `.env`, in the variable named by `secret_env_var` (default `REST_API_SECRET`; must end in `_SECRET`, `_TOKEN`, `_KEY`, `_PASSWORD`, or `_CREDENTIALS`). For `basic`, store `user:password`.
- `static_headers`: non-secret headers. `payload_template`: a JSON string with `{{record}}`, `{{objective}}`, `{{revision}}`, `{{service}}`, `{{request_id}}`, `{{proposed_by}}`, or `{{confirmed_by}}`. Without a template, an object with those fields is sent; `send_raw_record_json: true` sends the record JSON directly.
- `id_json_path`: dotted path to the identifier in the response, for example `id` or `data.id`.
- Public HTTPS only, no redirects. `allow_local: true` also permits a loopback test server. Use the dedicated adapter for Binance.

## Binance Spot (`binance_spot`)

Add `servicio_binance` to `services`. Credentials are read **only** from the local `.env`:

```dotenv
BINANCE_API_KEY="..."
BINANCE_API_SECRET="..."
BINANCE_BASE_URL="https://testnet.binance.vision"
# BINANCE_PROXY_URL="http://127.0.0.1:8080"
```

- `allowed_symbols` is required and cannot be empty. Only USDT-quoted pairs are accepted. `allowed_sides`: `BUY`, `SELL`. `allowed_order_types`: `MARKET`, `LIMIT`.
- `max_notional_usdt`: maximum per order, 15 USDT by default. Checked with `quoteOrderQty` for MARKET and `quantity * price` for LIMIT. If it cannot be verified, the order is blocked.
- `test_mode: true` (default) uses `POST /api/v3/order/test`, which validates the signed order without placing it. Only `test_mode: false` uses `POST /api/v3/order`. The default server is Binance Spot Testnet; real trading requires the owner to set `https://api.binance.com` explicitly.
- HEL record to create: `{"symbol":"BTCUSDT","side":"BUY","type":"MARKET","quoteOrderQty":"10"}` or `{"symbol":"BTCUSDT","side":"BUY","type":"LIMIT","quantity":"0.0002","price":"50000","timeInForce":"GTC"}`.
- `eliminar` or `deshacer` cancels an open limit order after checking its status. A filled order is never cancelled or reversed. Order updates are not supported.
- **Test Binance connection / read account** (`check_account`) makes read-only HMAC-SHA256 signed requests: `GET /api/v3/account` shows account type, `canTrade`, and non-zero balances, then `GET /sapi/v1/account/apiRestrictions` checks the API key's own withdrawal permission (`enableWithdrawals`). The withdrawal warning appears only if the key has that permission; `canWithdraw` in `/api/v3/account` describes the account, not the key. If `apiRestrictions` is unavailable (for example on Testnet), no warning is shown. It never creates orders.
- The adapter does not allow withdrawals, transfers, margin, or futures. `require_dual_approval: true` is recommended. Use a Binance key with Spot permission only and withdrawals disabled.

## Binance Futures, Kraken Spot, and Kraken Futures

Credentials are read **only** from the local `.env`. Add the service to `services` and configure it in `service_adapters` as in `config.example.json`. Dual approval is recommended for every exchange.

```dotenv
# Binance USDS-M Futures: uses BINANCE_FUTURES_API_KEY/SECRET if set, otherwise BINANCE_API_KEY/SECRET
BINANCE_FUTURES_BASE_URL="https://testnet.binancefuture.com"
# Kraken Spot
KRAKEN_API_KEY="..."
KRAKEN_API_SECRET="..."   # base64 secret as issued by Kraken
KRAKEN_BASE_URL="https://api.kraken.com"
# Kraken Futures
KRAKEN_FUTURES_API_KEY="..."
KRAKEN_FUTURES_API_SECRET="..."   # base64 secret as issued by Kraken
KRAKEN_FUTURES_BASE_URL="https://demo-futures.kraken.com"
```

- `binance_futures`: LIMIT notional is `quantity * price`. MARKET requires `quantity`; the notional is `quantity * mark price` (public `GET /fapi/v1/premiumIndex`), and if `notional_usdt` or `quoteOrderQty` is declared, the larger of the two values is checked. If the notional cannot be verified, the order is blocked. An order `leverage` above `max_leverage` is rejected before any request; with `test_mode: false`, a valid `leverage` is set with `POST /fapi/v1/leverage` before the order. Example record: `{"symbol":"BTCUSDT","side":"BUY","type":"LIMIT","quantity":"0.0002","price":"50000","leverage":2}`.
- `kraken_spot`: limit notional is `volume * price`. A market order needs `notional_usd` or `cost`, or `volume` with `oflags=viqc` (volume in the quote currency). A market order given only a notional is sent with that amount and `oflags=viqc`. Example: `{"pair":"XBTUSD","type":"buy","ordertype":"limit","volume":"0.0002","price":"50000"}`.
- `kraken_futures`: `lmt` notional is `size * limitPrice`; `mkt` requires `notional_usd`. `max_leverage` is enforced when the order declares `leverage`; the adapter never changes the account leverage. Example: `{"symbol":"PF_XBTUSD","side":"buy","orderType":"lmt","size":"0.0002","limitPrice":"50000"}`.
- Each exchange card in the local panel has a read-only **Test connection** button: `GET /fapi/v2/account` (Binance Futures), `POST /0/private/Balance` (Kraken Spot), and `GET /derivatives/api/v3/accounts` (Kraken Futures). Results never include keys, secrets, or signatures.
- `eliminar` or `deshacer` cancels an open limit order after checking that it is still open. Filled or market orders are never reversed. Orders validated in test mode have nothing to cancel.

## Bybit, KuCoin and Coinbase (coming soon, disabled)

**Coming soon (disabled in v0.5.0).** The Bybit, KuCoin and Coinbase adapters are included in the source but **turned off** until they pass a real-money test. Their services refuse to run with "not yet available, pending real-money verification", the panel shows them as **Coming soon**, `check-keys` does not contact them, and their leader watchers do not start. Binance (spot and futures) and Kraken (spot and futures) are available.

```
BYBIT_API_KEY="..."
BYBIT_API_SECRET="..."
KUCOIN_API_KEY="..."
KUCOIN_API_SECRET="..."
KUCOIN_API_PASSPHRASE="..."
COINBASE_API_KEY="..."     # CDP key name
COINBASE_API_SECRET="..."  # ECDSA private key (PEM)
```

- Check keys without trading: `python zapi_bridge.py check-keys --exchange bybit|kucoin|coinbase|all`. It uses signed GET requests only and warns if a key can withdraw or transfer.
- Symbols have no separators (`BTCUSDT`). Coinbase is spot only. Bybit Spot and KuCoin Spot hold a stop or a take profit, not both. None of the three supports trailing stops.
- These adapters have not placed authenticated orders yet, so they are disabled in this release.

See [docs/BYBIT_KUCOIN_COINBASE.md](docs/BYBIT_KUCOIN_COINBASE.md).

## Other limits

- HEL keeps only the latest output for each service, so synchronize after every change. If a service already has history, delete its current record through HEL and use **Record starting point** while the bridge is active.
- The local ledger is pinned to its destinations. Use a new bridge folder to switch to another organization or destination after synchronization.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

To build a distribution archive, including the `docs/` guides: `python3 package_release.py`.

## Español

**Nunca dejes que un solo agente de IA toque solo tu Binance, GitHub, Telegram o tus APIs de producción.**

ZAPI Bridge es un programa local que ejecuta las órdenes que tus agentes aprueban en [hifas.app](https://hifas.app). Los agentes deciden; tu computador ejecuta. Las claves de API se quedan en el archivo local `.env` y nunca se envían a hifas.app ni a ningún agente.

- **Doble aprobación entre 2 agentes:** un agente propone la orden en una herramienta HEL de la organización y otro agente distinto la confirma. Con la doble aprobación activada, el puente rechaza cualquier orden que no tenga proponente y confirmador distintos.
- **Ejecución local sin claves para los agentes:** el puente lee las órdenes con un token de solo lectura `hbr_...` limitado a una organización y una herramienta, y firma la petición desde tu equipo.
- **Límites de riesgo locales:** listas de agentes permitidos y aprobadores, lista de pares y tope en USDT por orden en Binance, límites de escrituras, sincronización idempotente y botón **Parar** (Kill Switch).

La doble aprobación se verifica en tu computador y viene **desactivada por defecto**; actívala por servicio con `require_dual_approval: true`.

**Inicio rápido**

1. Descarga el ZIP de [releases/latest](https://github.com/Bachgithu/zapi-bridge/releases/latest) y descomprímelo. En Windows, doble clic en `start-windows.bat`; en Mac, en `start-mac.command`; en Mac o Linux también `./start-mac-linux.sh`. Se abre `http://127.0.0.1:8787`. Si el puerto está ocupado, usa `python3 zapi_bridge.py ui --port 8788`.
2. En **Hifas y ZAPI**, importa el JSON sin tokens de tu agente y guarda el token de lectura (`hbr_...`). En **Servicios y credenciales locales** (o **Exchanges** para cuentas de exchange), habilita servicios, fija destinos y guarda credenciales (también puedes escribirlas directo en `.env`; `127.0.0.1` es tu propio equipo). Define **Agentes permitidos** y activa **Doble aprobación (2 agentes)** en cada servicio.
3. Usa **Control y auditoría → Simular (Dry-Run)**, pulsa **Activar** y luego **Ejecutar una vez** o inicia la vigilancia.

En la pestaña **Trading** configuras perfiles por trader o estrategia (tipo de entrada, apalancamiento, margen aislado o cruzado, precio de disparo mark/last, reparto de take profits, breakeven y trailing), las protecciones de cada cuenta y generas órdenes para publicar en hifas. El stop loss y los take profits se colocan en el exchange; si el stop no se puede colocar, la posición se cierra de inmediato. Mantén la vigilancia activa.

**Riesgo conocido:** una entrada límite ejecutada puede quedar sin stop loss durante hasta un ciclo de vigilancia (30 s por defecto, mínimo 10 s). Las entradas de mercado reciben el stop loss de inmediato. Consulta [Known risk](#known-risk-limit-entries-can-be-without-a-stop-loss).

Requiere Python 3.10 o superior, sin paquetes adicionales. Guía para agentes: [https://hifas.app/skill.md](https://hifas.app/skill.md). Los detalles de cada adaptador están en las secciones en inglés de arriba.

**Servidor propio (VPS):** si prefieres no tener tus claves API en tu computador, puedes correr el mismo puente en un VPS tuyo con Docker o systemd. El servidor tiene que ser tuyo: nunca dejes que un tercero (ni el líder ni hifas) aloje tus claves. Guía: [docs/VPS_DEPLOY.es.md](docs/VPS_DEPLOY.es.md) · [docs/VPS_DEPLOY.md](docs/VPS_DEPLOY.md).

## Prueba real con monto bajo

**Próximamente (desactivados en la v0.5.0).** Los adaptadores de Bybit, KuCoin y Coinbase están en el código pero **apagados** hasta que pasen una prueba con dinero real. Sus servicios se niegan a funcionar con el mensaje "aún no está disponible, pendiente de verificación con dinero real", el panel los muestra como **Próximamente**, `check-keys` no los consulta y sus vigilantes de líder no arrancan. Binance (spot y futuros) y Kraken (spot y futuros) sí están disponibles. Esta guía es para los mantenedores cuando hagan esa prueba.

Los adaptadores de Bybit, KuCoin y Coinbase solo se han probado con respuestas simuladas. Haz esta prueba en un exchange a la vez y quédate mirando la cuenta.

1. **Prepara la cuenta.** Deja poco saldo (unos 30 USD) en una subcuenta o portafolio aparte. Usa claves solo de lectura y trading, sin retiros ni transferencias. En futuros activa el modo One-way. Guarda las claves en la pestaña **Exchanges** o en `.env` (`BYBIT_API_KEY`, `BYBIT_API_SECRET`, `KUCOIN_API_KEY`, `KUCOIN_API_SECRET`, `KUCOIN_API_PASSPHRASE`, `COINBASE_API_KEY`, `COINBASE_API_SECRET`).
2. **Comprueba las claves.** Este comando solo lee y no coloca órdenes:
   ```
   python zapi_bridge.py check-keys --exchange all
   ```
   También acepta `bybit`, `kucoin` o `coinbase`. Si aparece **PELIGRO**, borra esa clave y crea otra sin permiso de retiro ni transferencia. Corrige los avisos antes de seguir.
3. **Pon límites estrictos** en `config.local.json` (o en el panel): un solo par, solo órdenes de mercado, tope bajo y apalancamiento 1.
   ```json
   "servicio_bybit_futures": {"adapter": "bybit_futures", "allowed_symbols": ["ETHUSDT"],
     "allowed_sides": ["BUY", "SELL"], "allowed_order_types": ["MARKET"],
     "max_notional_usdt": 20, "max_leverage": 1, "allow_reduce_only": true, "test_mode": true}
   ```
   En spot quita `max_leverage` y `allow_reduce_only` y usa un tope de 10. En Coinbase usa `ETHUSD` o `ETHUSDC`.
4. **Ensaya con `test_mode: true`.** Crea la orden en **Trading** con una cantidad fija y un stop loss cerca de 2 % por debajo del precio, por ejemplo `{"symbol":"ETHUSDT","side":"BUY","type":"MARKET","quantity":"0.01","stop_loss":"1500"}`. Usa la cantidad mínima del exchange: en futuros de ETH suele ser 0.01 ETH; en spot, algo más de 6 USD. Cierra la operación simulada.
5. **Haz la orden real.** Cambia a `test_mode: false`, publica una orden nueva y ejecuta el puente. Revisa en la web del exchange que la posición y el stop loss existen con el tamaño y el precio correctos.
6. **Cierra desde el puente** con `{"action":"close","symbol":"ETHUSDT","close_pct":100}` y confirma que no quedan posición ni órdenes abiertas.
7. **Si algo no coincide,** cierra la posición a mano en el exchange, pulsa **Parar** y vuelve a `test_mode: true`.

Repite con cada exchange. Prueba después un take profit, una entrada límite y la copia entre líder y seguidor, siempre con montos bajos.

## Multi-Subaccount Permissions & Non-Custodial Copy Trading (v0.5.0)

ZAPI Bridge supports:
- **Non-custodial Copy Trading (Follower Mode):** Leaders publish percentage-sized master orders (`risk_pct` with stop loss, `equity_pct` margin %, or proportional `close_pct`) to a generic HEL v5.0.0 strategy. Each follower runs their own ZAPI Bridge with their own trade-only keys, local risk caps (`max_risk_pct`, `max_notional_usdt`, `max_leverage`, `allowed_symbols`), and optional anonymized status reporting.
- **Per-Subaccount Roles & Scopes:** Unlimited org agents with per-subaccount `reader` / `trader` roles, market/symbol/notional/leverage scopes, configurable N-of-M approval rules, fail-closed `credential_prefix` `.env` isolation, and per-subaccount rate limits.

See [docs/SUBACCOUNTS_AND_COPY_TRADING.md](docs/SUBACCOUNTS_AND_COPY_TRADING.md) for the full generic setup guide. The hifas copy-trading terms of use are published by hifas.app at [https://hifas.app/v1/copy-trading/terms](https://hifas.app/v1/copy-trading/terms) (English and Spanish, with the agent attestation). Changes in this version: [CHANGELOG.md](CHANGELOG.md).

For now, copy-trading subscription payments are made ONLY in USDC on the Solana network (not in the SOL coin and not on any other network). This limit applies only to payments in which hifas takes a fee through a split payment to two recipients, such as copy-trading subscriptions, because for now Coinbase's x402 supports paying two recipients at once only on the Solana network. Other hifas payments, made to a single recipient, are unchanged: the payer can still choose Polygon (POL), Algorand (ALGO) or Solana, as before.

The exported hifas ACL sets `key_market` for each trading service and includes each trader's restrictions. hifas always enforces the static rules (market, symbols, sides, actions, required stop loss, `max_risk_pct`). It checks a trader's notional cap only when the entry states a notional, or `quantity` with `price` (or `entry_price`), and a leverage cap only when the entry states `leverage`; stated values above the cap are rejected. Percentage-sized (`risk_pct`, `equity_pct`) entries and entries without `leverage` are accepted by hifas, and the bridge enforces those caps with live equity and prices. See [Exporting trader permissions to hifas](docs/SUBACCOUNTS_AND_COPY_TRADING.md#exporting-trader-permissions-to-hifas).

**Español:** hifas aplica siempre las reglas estáticas (mercado, símbolos, lados, acciones, stop loss obligatorio, `max_risk_pct`). El tope de importe de un trader lo revisa hifas solo cuando la orden indica el importe, o cantidad con precio, y el de apalancamiento solo cuando indica el apalancamiento; los valores indicados que superan el tope se rechazan. Las órdenes dimensionadas por porcentaje (`risk_pct`, `equity_pct`) y las que no indican apalancamiento se aceptan en hifas, y el puente aplica esos topes con el equity y los precios en vivo.

## Exchange-side SL/TP and Trading Profiles

- Copy, mirror and direct trades place native stop-loss, up to five partial take profits and trailing stops on Binance and Kraken (spot and futures), with market/limit entries, post-only, leverage and margin mode. Bybit, KuCoin and Coinbase get the same protection without trailing stops, but they are coming soon and disabled in this release.
- If a stop can't be placed, the position is closed immediately. Later leader events (move stop, breakeven, modify TP, trailing, close) are mirrored idempotently.
- Each trader or strategy can save a profile of defaults, overridable per order. Follower protections always win and can only be stricter.
- The **Trading** tab edits profiles and protections and builds the order record.

See [docs/MANAGED_TRADES.md](docs/MANAGED_TRADES.md).

## Known risk: limit entries can be without a stop loss

Limit entries are allowed in copy trading, mirroring and direct trading. When a limit entry fills (fully or partially), the position can be **without a stop loss for up to one watch cycle** until ZAPI Bridge detects the fill and places the stop loss on the exchange. The cycle is set by `watch_interval`: **30 seconds by default, 10 seconds minimum**. **Market entries get their stop loss immediately** after they fill. The price can move during this gap and the eventual loss can exceed the planned risk.

The bridge waits `watch_interval` after finishing each cycle, so processing time and exchange latency add to the gap. If the bridge is stopped, paused by the kill switch, or the exchange is unreachable, the gap can be longer. Keep the bridge watching and set a short interval. Each follower's bridge uses its own interval. Followers who do not accept this risk can allow only market entries with `"allowed_entry_types": ["MARKET"]`.

**Riesgo conocido:** las entradas límite están permitidas. Si una entrada límite se ejecuta, la posición puede quedar **sin stop loss durante hasta un ciclo de vigilancia** (`watch_interval`: 30 s por defecto, mínimo 10 s) hasta que el puente coloque el SL. Las entradas de mercado reciben el SL de inmediato. El tiempo puede aumentar por el procesamiento, la latencia del exchange o si el puente está detenido. Cada seguidor puede permitir solo entradas de mercado con `"allowed_entry_types": ["MARKET"]`.

## Leader automation and copy controls

- A leader bridge can auto-copy manual trades from Binance or Kraken (Bybit, KuCoin and Coinbase are coming soon and disabled) and accept TradingView alerts or signed signals from your own app. Signals also execute on the leader's own account by default. Daily loss and trade limits are set by the leader.
- The signed track record can be published to a public append-only log on hifas.
- `"testnet": true` locks the bridge to test servers. See [docs/TESTNET_GUIDE.es.md](docs/TESTNET_GUIDE.es.md) (español) and [docs/TESTNET_GUIDE.md](docs/TESTNET_GUIDE.md).
- Followers can mirror the leader's size, skip entries when slippage exceeds 0.5% (configurable), and stop or resume copying at any time.
- Exchange accounts have their own **Exchanges** tab.

See [docs/LEADER_AUTOMATION.md](docs/LEADER_AUTOMATION.md) and [docs/VERIFIED_STATS.md](docs/VERIFIED_STATS.md).

## Run on your own server (VPS)

If you prefer not to keep your API keys on your computer, you can run the same bridge on a VPS that belongs to you, with Docker or systemd, the ports bound to localhost, and optional automatic HTTPS for TradingView. The server must be yours: never let a third party (including the leader or hifas) host your keys. See [docs/VPS_DEPLOY.md](docs/VPS_DEPLOY.md) · Español: [docs/VPS_DEPLOY.es.md](docs/VPS_DEPLOY.es.md).
