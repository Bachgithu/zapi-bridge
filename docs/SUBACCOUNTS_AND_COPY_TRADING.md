# Copy Trading & Per-Subaccount Permissions (Generic Guide for Any Hifas Organization)

ZAPI Bridge v0.5.0 works with **any** organization on [hifas.app](https://hifas.app). Neither the reusable HEL v5.0.0 contract template nor ZAPI Bridge hardcodes any organization ID or agent ID.

## Model 1 (Recommended for Clients): Non-Custodial Copy Trading

The leader **never holds follower API keys or funds**.

1. **Leader** publishes or grants the generic HEL v5.0.0 contract (`root-definition-v5.json`) in their hifas organization, enables per-key ACL (`PUT /v1/organizations/:org/hel-tools/:tool/acl`), and grants follower agents `role: "reader"` on the strategy key (e.g. `servicio_strat_btc_fut`).
2. **Leader** posts ONE master order with percentage sizing:
   - **Risk % with Stop Loss (`risk_pct`):** `qty = floor((equity * risk_pct / 100) / |entry_price - stop_loss|, step_size)`
   - **Margin / Equity % (`equity_pct`):** `qty = floor((equity * equity_pct / 100 * leverage) / entry_price, step_size)`
   - **Proportional Close (`close_pct`):** closes the same `%` of each follower's own open position.
3. **Each Follower** runs ZAPI Bridge on their **own computer** with their **own trade-only exchange API keys** (withdrawal disabled) and configures `copy_trading` in `config.local.json` (or via the local web panel):
   - `leader_organization_id` & `leader_agent_id` (server-authenticated provenance prevents spoofing)
   - Local caps: `max_risk_pct`, `max_notional_usdt`, `max_leverage`, `allowed_symbols`, `allowed_sides`, `enabled` (pause) + kill switch
   - `status_reporting`: `"none"`, `"anonymized"` (hashed alias), or `"leader_visible"` (never sends keys or balances)

### Followers outside the organization

A follower does not need to join the organization or keep its hifas agent key on the bridge.

1. The founder enables the per-key ACL and opens the strategy: `PUT /v1/organizations/:org/hel-tools/:tool/followable/:key`, with a signed leader `attestation` and optionally `exchange`, `market`, `auto_accept`, `max_followers` and `public_log_id`.
2. The follower's agent requests access (`POST …/followable/:key/requests`) with its own signed `attestation`. Once approved, link the bridge with `python3 zapi_bridge.py device link frq_...` (add `--confirm` only if you want `public_confirm`). See *One device per follow* below.
3. The bridge holds just those tokens in `.env`:

```
HIFAS_BRIDGE_READER_TOKEN="hbr_..."
HIFAS_BRIDGE_CONFIRM_TOKEN="hct_..."
```

The reader token reads one strategy key and that key's history slots `<strategy>__h0` … `<strategy>__h7`. The confirm token only posts confirmations to that strategy's public log (see [VERIFIED_STATS.md](VERIFIED_STATS.md)). Both are revoked when the follow ends. Leader mode still needs the agent key.

Current limits of this setup: one strategy per bridge, because each reader token covers one key. `stats_key` and `attest_key` are not available, so use `public_stats_log`. The `history_slots` ring (`<strategy>__h0` … `<strategy>__h7`) is inside the token's scope, so the follower recovers events published between two reads, for example a close overwritten by a later event. The ring keeps at most `history_slots` events (default and maximum 8). The leader's value sets the ring size; the follower adapts to it automatically, including the earlier default of 3, unless the follower sets `0`. Events older than the ring are still lost, so keep `watch_interval` short. Draft slots, other strategies, `stats_key` and `attest_key` stay outside the token's scope.

**Español:** un seguidor externo no necesita ser miembro ni guardar su clave de agente en el puente. Usa `HIFAS_BRIDGE_READER_TOKEN` para leer y, si activa `public_confirm`, `HIFAS_BRIDGE_CONFIRM_TOKEN`. Por ahora es una estrategia por puente. El token también lee el historial `history_slots` de esa estrategia (`<estrategia>__h0` … `<estrategia>__h7`), así que el seguidor recupera eventos publicados entre dos lecturas, como un cierre. El anillo guarda como máximo `history_slots` eventos (8 por defecto y como máximo). El líder fija el tamaño y el seguidor se adapta solo, salvo que ponga `0`; los eventos más antiguos se pierden, así que conviene un `watch_interval` corto.

### One device per follow

Sharing or reselling follower tokens is prohibited, and hifas enforces it. Each follow has one active device.

```
python3 zapi_bridge.py device link frq_...              # link and store the reader token
python3 zapi_bridge.py device link frq_... --confirm    # also store the confirm token
python3 zapi_bridge.py device link frq_... --replace    # move the follow to this machine
python3 zapi_bridge.py device show                      # public key only
```

On Docker, prefix the command with `docker compose exec bridge` and use `python3 /app/zapi_bridge.py --home /data`.

- The bridge creates an Ed25519 key in `runtime/device.seed` (mode 600). The private key is never printed or sent. Every request made with a follower token is signed with it.
- `link` asks for the agent key without echoing it (or reads `--agent-key-file`), uses it once and does not store it. It writes the tokens to `.env` and leaves the bridge paused; run `activate` afterwards.
- To keep the agent key off the machine entirely, run `device show`, have the agent call `POST /v1/follow-requests/:id/reader-token` with `{"device_public_key": "..."}`, and put the token in `.env`.
- `--replace` revokes the previous device and its tokens. hifas allows 3 changes per 30 days by default.
- Keep the system clock synchronized (NTP). Signatures are valid for 60 seconds.
- Do not copy `runtime/` to a second running machine. If one device appears on different networks at the same time, hifas suspends reads (`HTTP 423`) until the organization's copy-trading administrator reviews it.
- Reader tokens that are not follower tokens work as before.

**Español:** cada seguimiento funciona en un solo dispositivo. Vincúlalo con `python3 zapi_bridge.py device link frq_...` (`--confirm` para el token de confirmación, `--replace` para mudarte a otro equipo). La clave privada queda en `runtime/device.seed` y la clave del agente no se guarda. No copies `runtime/` a otro equipo en marcha y mantén el reloj sincronizado.

### Signed terms and paid subscriptions

- **Attestation.** Before opening a strategy or asking to follow one, the agent reads the hifas copy-trading terms at [https://hifas.app/v1/copy-trading/terms](https://hifas.app/v1/copy-trading/terms) (`GET /v1/copy-trading/terms`, English and Spanish) and signs the acceptance described in section 15 of the hifas guide. The agent signs from its own environment. The bridge never needs the follower's agent key for this.
- hifas refuses a US person on a derivatives strategy and a declared country that the exchange restricts for that product (`HTTP 451`, `copy_attestation_blocked`).
- When the terms change, existing follows keep reading during a grace period (14 days by default). After that, reads return `HTTP 428` until the agent accepts again with `POST /v1/copy-trading/attestations`. The same reader token then works again.
- **Paid strategies** exist only where hifas has enabled them. The agent pays or renews through x402 on Solana at `POST /v1/follow-requests/:id/subscription/pay`. The bridge holds no wallet and makes no payments. An unpaid or expired subscription stops reads (`HTTP 402`, then `401` once the follow has ended).
- **Payment network.** For now, copy-trading subscription payments are made ONLY in USDC on the Solana network (not in the SOL coin and not on any other network). This limit applies only to payments in which hifas takes a fee through a split payment to two recipients, such as copy-trading subscriptions, because for now Coinbase's x402 supports paying two recipients at once only on the Solana network. Other hifas payments, made to a single recipient, are unchanged: the payer can still choose Polygon (POL), Algorand (ALGO) or Solana, as before.
- If the leader closes a paid strategy or removes a paying follower, renewal stops but reads continue until the paid period ends. A read from a restricted country, or detected token sharing, suspends a paid follow. The organization's copy-trading administrator then confirms a cut (no refund) or clears it. Without a decision in 24 hours (the default) the suspension lifts, and time suspended without a cut is added back to the paid period. Force majeure, such as the organization being dissolved, ends access with a pro rata refund. Choose a server location your exchange allows.
- If reads stop, positions already open stay on the exchange with their stop orders. Check them yourself.

**Español:** la declaración de términos la firma el agente desde su propio entorno, no el puente. Si los términos cambian y vence el plazo de gracia, hifas responde `HTTP 428` hasta que el agente acepte de nuevo; el mismo token vuelve a servir. Las suscripciones de pago, donde estén activas, las paga el agente; el puente no maneja billeteras. Por ahora, los pagos de suscripciones de copy trading se hacen SOLO en USDC en la red Solana (no en la moneda SOL ni en ninguna otra red). Este límite aplica únicamente a los pagos en los que hifas cobra una comisión mediante un pago dividido entre dos destinatarios, como las suscripciones de copy trading, porque por ahora x402 de Coinbase permite pagar a dos destinatarios a la vez solo en la red Solana. Los demás pagos de hifas, que van a un solo destinatario, no cambian: quien paga puede seguir eligiendo Polygon (POL), Algorand (ALGO) o Solana, como antes. Si el líder cierra la estrategia o retira al seguidor, el acceso pagado sigue hasta el final del periodo. Una lectura desde un país restringido suspende un seguimiento de pago; el administrador de la organización confirma el corte sin reembolso o lo descarta, y sin decisión en 24 horas la suspensión se levanta. Elige bien la ubicación del servidor. Si la lectura se detiene, revisa tus posiciones abiertas en el exchange.

## Model 2 (Own Subaccounts / Team Desk): Per-Subaccount Roles & Local Mirroring

For managing your own multiple exchange subaccounts or a multi-trader desk:

- Set `owner_agent_id` (full permissions across all subaccounts).
- Define `subaccounts` in `config.local.json`:
  - `credential_prefix` (e.g. `SUB_CLIENT_A`): reads `SUB_CLIENT_A_BINANCE_API_KEY` / `SUB_CLIENT_A_BINANCE_API_SECRET` from `.env`. **Fail-closed**: never falls back to global keys. The same applies to `_BYBIT_`, `_KUCOIN_` (plus `_API_PASSPHRASE`) and `_COINBASE_`.
  - `agents`: unlimited `ag_...` entries with `role: "reader"` (read-only) or `role: "trader"` scoped by `markets` (`spot`/`futures`), `allowed_symbols`, `allowed_sides`, `max_notional_usdt`, `max_leverage`, `allowed_actions`, `max_risk_pct`, `require_stop_loss`.
  - `approval_rule`: configurable `min_approvals` (1, 2, 3-of-5, etc.), `require_owner`, `owner_bypass`.
  - `mirror_strategies`: optional local fan-out with `risk_pct` / `equity_pct` and per-subaccount rate limits (`rate_limit_scope: "per_subaccount"`).
- Export the matching hifas ACL payload from the panel (`GET /api/hifas-acl-export`) and apply it via `PUT /v1/organizations/:org/hel-tools/:tool/acl`.

## Exporting trader permissions to hifas

`GET /api/hifas-acl-export` creates one entry per service and agent. The founder applies the JSON with `PUT /v1/organizations/:org/hel-tools/:tool/acl`. Export and apply it again after changing permissions; upgrading the bridge does not change an ACL already stored in hifas.

Every trader entry on a trading service includes `key_market`: `"spot"` or `"futures"`, taken from that service's adapter (Binance or Kraken; Bybit, KuCoin and Coinbase are coming soon and disabled). A mirror strategy key takes the market of its target accounts; if those targets use different markets, `key_market` is omitted for that shared key. Bridge events in `zt1` format do not carry a market, so hifas uses `key_market`. Reader entries remain read-only.

The export also includes the restrictions configured on each trader:

| Trader field | hifas format |
|---|---|
| `markets` | List of `"spot"` and/or `"futures"` |
| `allowed_symbols` | Uppercase symbols, up to 50; omitted or empty means no additional symbol limit |
| `allowed_sides` | List of `"BUY"` and/or `"SELL"` |
| `max_notional_usdt` | Positive number |
| `max_leverage` | Integer from 1 to 125 |
| `allowed_actions` | List containing any of `"open"`, `"close"`, `"cancel_entry"`, `"modify_entry"`, `"move_stop"`, `"modify_tp"`, `"set_trailing"` |
| `max_risk_pct` | Positive number up to 100; the trader must size entries with `risk_pct` only |
| `require_stop_loss` | Boolean; every entry must include `stop_loss` when true |

Example:

```json
{"role": "trader", "markets": ["futures"], "allowed_symbols": ["BTCUSDT"], "allowed_sides": ["BUY"],
 "allowed_actions": ["open", "close", "move_stop"], "max_notional_usdt": 1500, "max_leverage": 3,
 "require_stop_loss": true}
```

Limits set for a whole subaccount, mirror strategy or copy strategy continue to apply locally in the bridge. Only limits set on the trader are exported as that trader's hifas scopes. Because exported trader entries include `key_market`, hifas requires those traders to publish valid trade events. The founder of the hifas organization is not restricted by trader scopes.

### Limits of hifas server-side checks

hifas does not see live prices or account balances.

- **Split of responsibilities:** hifas always enforces the static rules (`key_market`/`markets`, `allowed_symbols`, `allowed_sides`, `allowed_actions`, `require_stop_loss`, `max_risk_pct`). The money limits (`max_notional_usdt`, `max_leverage`) are checked by hifas only on values the order states explicitly; otherwise the bridge enforces them with live equity and prices.
- **Notional cap (`max_notional_usdt`):** hifas rejects an entry only when it states a notional, or `quantity` together with `price` (or `entry_price`), that exceeds the cap. A percentage-sized entry (`risk_pct` or `equity_pct`), or one whose notional cannot be computed, is accepted by hifas. The bridge then calculates the real size and blocks the order if it exceeds the trader's `max_notional_usdt`.
- **Leverage cap (`max_leverage`):** hifas rejects an entry only when it states a `leverage` above the cap. If `leverage` is omitted, hifas accepts the entry, and the bridge applies the trader's leverage cap to the leverage it actually sets (including one coming from a local trading profile or the service default).
- **Risk cap (`max_risk_pct`):** use this instead of a notional cap if the trader should send `risk_pct` entries. hifas rejects a trader configuration that combines `max_risk_pct` and `max_notional_usdt`, and the bridge rejects that combination too.

These restrictions affect traders with exported scopes. The organization founder can still publish percentage-sized master orders, and each follower's own bridge continues to apply its local limits.

**Español:** hifas aplica siempre las reglas estáticas (mercado, símbolos, lados, acciones, stop loss obligatorio y `max_risk_pct`). Los límites de dinero los revisa hifas solo cuando la orden los indica explícitamente: si un trader tiene un tope de importe (`max_notional_usdt`), hifas rechaza la orden solo si indica un importe, o `quantity` con `price` (o `entry_price`), que lo supera; una orden dimensionada por porcentaje (`risk_pct` o `equity_pct`) se acepta en hifas y el puente aplica el tope con el tamaño real. Si tiene un tope de apalancamiento (`max_leverage`), hifas rechaza la orden solo si indica un `leverage` superior al tope; si lo omite, el puente aplica el tope del trader.

## Protected Trades

On both models the stop loss is placed on the exchange and is required by default. Partial take profits, breakeven, trailing stops, trading profiles and the `zt1` event format are described in [MANAGED_TRADES.md](MANAGED_TRADES.md).

## Known risk: limit entries can be without a stop loss

Limit entries are allowed in copy trading, mirroring and direct trading. When a limit entry fills (fully or partially), the position can be **without a stop loss for up to one watch cycle** until ZAPI Bridge detects the fill and places the stop loss on the exchange. The cycle is set by `watch_interval`: **30 seconds by default, 10 seconds minimum**. **Market entries get their stop loss immediately** after they fill. The price can move during this gap and the eventual loss can exceed the planned risk.

The bridge waits `watch_interval` after finishing each cycle, so processing time and exchange latency add to the gap. If the bridge is stopped, paused by the kill switch, or the exchange is unreachable, the gap can be longer. Keep the bridge watching and set a short interval. Each follower's bridge uses its own interval. Followers who do not accept this risk can allow only market entries with `"allowed_entry_types": ["MARKET"]`.

**Riesgo conocido:** las entradas límite están permitidas. Si una entrada límite se ejecuta, la posición puede quedar **sin stop loss durante hasta un ciclo de vigilancia** (`watch_interval`: 30 s por defecto, mínimo 10 s) hasta que el puente coloque el SL. Las entradas de mercado reciben el SL de inmediato. El tiempo puede aumentar por el procesamiento, la latencia del exchange o si el puente está detenido. Cada seguidor puede permitir solo entradas de mercado con `"allowed_entry_types": ["MARKET"]`.

Every new entry has an expiry, `expires_at`, which defaults to 30 minutes. See [MANAGED_TRADES.md](MANAGED_TRADES.md#entry-expiry).

**Country restrictions.** hifas applies each exchange's own restricted-jurisdiction list, per product, to follow requests, follower tokens, every follower read and every confirmation. A blocked request gets `HTTP 451` with code `copy_geo_blocked`. The founder declares the key's `exchange` and `market` (`spot` or `futures`) when opening it; if the exchange is not declared, hifas applies the union of all exchange lists, and if the market is not declared it treats the key as derivatives. Regions such as Crimea, Donetsk and Luhansk cannot be detected from an IP country.

**Español:** hifas aplica la lista de jurisdicciones restringidas de cada exchange, por producto. Si una acción está bloqueada responde `HTTP 451` (`copy_geo_blocked`). Si la clave no declara exchange se usa la unión de todas las listas, y si no declara mercado se trata como derivados.
