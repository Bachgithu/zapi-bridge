# Managed Trades: Exchange-side SL/TP, Profiles and Protections

Copy trading, subaccount mirroring and direct orders can place real stop-loss, take-profit and trailing orders on the exchange. Everything is configured in the local panel (**04 Trading**) or in `config.local.json`.

> Verified with simulations and mocked exchange responses only. Try it in `test_mode` and on a testnet before using real funds.

## When the trade engine is used

- **Copy trading** and **mirroring**: always. Strategy keys need no adapter of their own; the panel adds them to `services`.
- **Direct orders**: when the record is a `zt1` string, uses any managed field (including `stop_loss`, `risk_pct`, `close_pct`), or the subaccount sets `"managed_trades": true`. Plain orders without those fields keep the classic behaviour.

The target service's own limits (`allowed_symbols`, sides, order types, max notional, max leverage) and the trader's scope always apply as well.

## Support per exchange

| Exchange | Entry | SL / TP | Trigger | Margin | Trailing |
|---|---|---|---|---|---|
| Binance USD-M Futures | MARKET, LIMIT GTC/IOC/FOK/GTX | Algo Service `STOP_MARKET` / `TAKE_PROFIT_MARKET`, reduce-only or `closePosition` | last, mark | isolated, cross | 0.1–20%, with activation |
| Kraken Futures (PF_) | mkt, lmt, ioc, fok, post | `stp` / `take_profit`, reduce-only | mark, last, index | isolated, cross | 0.1–50%, no activation |
| Binance Spot | MARKET, LIMIT GTC/IOC/FOK, LIMIT_MAKER | One OCO per TP slice, plain stop for the rest | last | n/a | per pair, no activation |
| Kraken Spot | market, limit GTC/IOC/FOK, post | One OCO group (`AddGroup`) per TP slice | last, index | n/a | 0.1–20%, no activation |
| Bybit Futures *(coming soon, disabled)* | MARKET, LIMIT GTC/IOC/FOK, PostOnly | Conditional market orders, reduce-only | last, mark, index | isolated, cross (account-wide) | n/a |
| Bybit Spot *(coming soon, disabled)* | MARKET, LIMIT GTC/IOC/FOK, PostOnly | `tpslOrder`: SL or TP, not both | last | n/a | n/a |
| KuCoin Futures *(coming soon, disabled)* | market, limit GTC/IOC, post-only | `closeOrder` stop and reduce-only TP stops | last, mark, index | isolated, cross | n/a |
| KuCoin Spot *(coming soon, disabled)* | market, limit GTC/IOC/FOK, post-only | Stop order: SL or TP, not both | last | n/a | n/a |
| Coinbase Spot *(coming soon, disabled)* | market, limit GTC/IOC/FOK, post-only | Bracket per TP slice; stop-limit for a lone stop | last | n/a | n/a |

Details for Bybit, KuCoin and Coinbase: [BYBIT_KUCOIN_COINBASE.md](BYBIT_KUCOIN_COINBASE.md). These three are coming soon and disabled in v0.5.0.

An unsupported option explicitly set on an order rejects it (`blocked_unsupported`) unless `on_unsupported: "skip"`. Options inherited from a profile are skipped with a note. Locally forced options are never skipped.

## Lifecycle

1. **Entry.** Market orders with `entry_price` are refused if the market moved more than `max_entry_deviation_pct`. Leverage and margin mode are set first; if the order gives no leverage, the lowest local cap is applied.
2. **Protection.** Once filled, one stop covers the whole position and up to five take profits split it. Rounding leftovers go to the last TP; slices below the exchange minimum are merged. If a take profit is rejected the trade stays open with its stop and a note.
3. **Safety exit.** If the stop cannot be placed, or later disappears, the position is closed at market (`blocked_protection_failed`). If that close also fails, `blocked_emergency_close_failed` is logged and retried every cycle.
4. **Modifications.** Each is a new event with its own `request_id`, pointing at the original through `ref` (or `symbol`). On futures the new stop is placed before the old one is removed. On spot the protections are cancelled and rebuilt.
5. **Close.** `close_pct` closes at market. Partial closes resize protections; a full close cancels all of them.

Each exchange order is recorded under `(strategy, request_id, account, leg)` before sending, so replays never duplicate orders. The kill switch stops everything, including protective actions by the bridge; orders already on the exchange remain.

## Trading profiles

```json
"trading_profiles": {
  "servicio_strat_btc": {"margin_mode": "isolated"},
  "ag_0123456789abcdef": {
    "entry_type": "LIMIT", "time_in_force": "GTC", "post_only": true, "leverage": 5,
    "margin_mode": "cross", "trigger_type": "mark", "tp_split": [50, 30, 20],
    "auto_breakeven": 1, "breakeven_offset_bps": 10, "trailing": {"callback_pct": 1.5}
  }
}
```

Precedence, highest first: **order field > trader profile > strategy profile > exchange default**. Optional: `risk_pct`, `on_unsupported`, `sl_mode` (`reduce_only` | `close_position`). `tp_split` applies when the order lists TP prices without percentages. Use `auto_breakeven: 0` or `trailing: false` on an order to switch a default off.

Profiles live on one computer. For remote followers, build the order with the **Order builder** (`POST /api/trades/compose`), which writes the profile values into the record.

## Per-account protections

Accepted on copy strategies, mirror strategies and subaccounts. They are applied after profiles:

| Key | Effect |
|---|---|
| `require_stop_loss` | Default `true` |
| `allow_stop_loosening` | Default `false` for copy/mirror, `true` for direct orders |
| `allowed_margin_modes`, `allowed_trigger_types`, `allowed_entry_types` | Reject anything else; the first margin mode/trigger is used when none is given |
| `breakeven_after_tp` | Force auto-breakeven no later than this TP |
| `max_trailing_pct` | Narrow any wider trailing distance |
| `fallback_trailing_pct` | Add trailing when the order has none |
| `max_entry_deviation_pct` | Default 0.5 for copies and mirrors, 1 for direct orders. See LEADER_AUTOMATION.md for `slippage_policy` |
| `max_risk_pct` | Cap on risk per trade, also for equity and fixed sizing |

Followers cannot remove an active trailing stop. `modify_entry` re-sizes the pending entry, so the stop may sit further away while risk stays within the same budget.

## Events

Publish each event to the strategy key with `objective: "crear"` and a unique `request_id`. Records may be JSON or `zt1;...`, at most 200 characters.

```
zt1;o;s=BTCUSDT;d=b;t=l;p=99000;o=1;sl=97000;tp=101000:50,103000:30,105000:20;r=3;l=5;mm=i;w=m;b=1
zt1;s;sl=be;i=trade_001
zt1;t;p=103500;i=trade_001;ti=2
zt1;r;tr=1:102000;i=trade_001
zt1;m;p=99500;i=trade_001
zt1;x;i=trade_001
zt1;c;i=trade_001;c=100
```

| Action | Code | Fields |
|---|---|---|
| `open` | `o` | auto_breakeven, breakeven_offset_bps, entry_price, equity_pct, expires_at, leverage, margin_mode, on_unsupported, post_only, price, profile_defaults, quantity, risk_pct, side, sl_mode, stop_loss, symbol, take_profits, time_in_force, trailing, trigger_type, type |
| `close` | `c` | close_pct, entry_price, expires_at, price, ref, side, symbol, type |
| `cancel_entry` | `x` | expires_at, ref, symbol |
| `modify_entry` | `m` | expires_at, post_only, price, ref, stop_loss, symbol, take_profits, time_in_force |
| `move_stop` | `s` | breakeven_offset_bps, expires_at, ref, stop_loss, symbol |
| `modify_tp` | `t` | expires_at, price, ref, symbol, take_profits, tp_index |
| `set_trailing` | `r` | expires_at, ref, symbol, trailing |

`move_stop.stop_loss` accepts `breakeven`, computed from each account's own fill. `expires_at` is a Unix timestamp, required for every new entry; `modify_tp` with an empty list removes take profits.

| Field | zt1 | Values |
|---|---|---|
| `symbol` | `s` |  |
| `side` | `d` | BUY=b, SELL=s |
| `type` | `t` | MARKET=m, LIMIT=l |
| `price` | `p` |  |
| `entry_price` | `e` |  |
| `time_in_force` | `f` | GTC=g, IOC=i, FOK=f |
| `post_only` | `o` | true=1, false=0 |
| `stop_loss` | `sl` | breakeven=be |
| `take_profits` | `tp` | price[:pct],price[:pct] or - for none (max 5) |
| `risk_pct` | `r` |  |
| `equity_pct` | `q` |  |
| `quantity` | `n` |  |
| `leverage` | `l` |  |
| `margin_mode` | `mm` | isolated=i, cross=c |
| `trigger_type` | `w` | mark=m, last=l, index=x |
| `auto_breakeven` | `b` | 0 (off) or TP index |
| `breakeven_offset_bps` | `bo` |  |
| `trailing` | `tr` | callback_pct[:activation_price] or - to disable |
| `on_unsupported` | `u` | reject=r, skip=s |
| `sl_mode` | `sm` | reduce_only=r, close_position=c |
| `expires_at` | `x` |  |
| `ref` | `i` |  |
| `close_pct` | `c` |  |
| `tp_index` | `ti` |  |
| `profile_defaults` | `pd` | leverage=l, margin_mode=m, trigger_type=w, trailing=t, sl_mode=s, auto_breakeven=b |

## Entry expiry

Every new entry (market or limit) for copy trading, mirroring or direct managed orders must have `expires_at`, a Unix timestamp in seconds. The **Order builder** and `POST /api/trades/compose` write it into every entry record. The default is **30 minutes** from when the record is built; you can choose another future time.

If an agent publishes an entry directly to hifas without `expires_at`, the bridge assigns the 30-minute default from the publication time reported by hifas (`updated_at`). If hifas does not report that time, the bridge counts 30 minutes from when it first read the entry and saves that deadline, so retries and restarts do not extend it. In that fallback case the bridge cannot know how long the entry existed before it first read it; leaders who want to prevent a late follower from entering an old trade should include `expires_at` explicitly.

An expired entry is rejected with `blocked_expired`. The bridge checks again just before sending the entry. Null, zero or negative values cannot disable expiry. Closing, cancelling and protective changes do not get a default expiry, so an open position remains protected.

This deadline limits when the bridge **sends** a new entry to the exchange. A GTC limit order already placed on the exchange follows its time in force and stays there until it fills or is cancelled with `cancel_entry`. Classic plain orders that do not use the trade engine keep their existing behaviour.

## Known risk: limit entries can be without a stop loss

Limit entries are allowed in copy trading, mirroring and direct trading. When a limit entry fills (fully or partially), the position can be **without a stop loss for up to one watch cycle** until ZAPI Bridge detects the fill and places the stop loss on the exchange. The cycle is set by `watch_interval`: **30 seconds by default, 10 seconds minimum**. **Market entries get their stop loss immediately** after they fill. The price can move during this gap and the eventual loss can exceed the planned risk.

The bridge waits `watch_interval` after finishing each cycle, so processing time and exchange latency add to the gap. If the bridge is stopped, paused by the kill switch, or the exchange is unreachable, the gap can be longer. Keep the bridge watching and set a short interval. Each follower's bridge uses its own interval. Followers who do not accept this risk can allow only market entries with `"allowed_entry_types": ["MARKET"]`.

**Riesgo conocido:** las entradas límite están permitidas. Si una entrada límite se ejecuta, la posición puede quedar **sin stop loss durante hasta un ciclo de vigilancia** (`watch_interval`: 30 s por defecto, mínimo 10 s) hasta que el puente coloque el SL. Las entradas de mercado reciben el SL de inmediato. El tiempo puede aumentar por el procesamiento, la latencia del exchange o si el puente está detenido. Cada seguidor puede permitir solo entradas de mercado con `"allowed_entry_types": ["MARKET"]`.

## Limitations

- Fills, auto-breakeven and cleanup are processed on each watch cycle (30 s by default, minimum 10 s). See [Known risk](#known-risk-limit-entries-can-be-without-a-stop-loss).
- HEL keeps only the latest event per key. If two events are published between polls the first is missed and `blocked_gap` is logged. Space events out.
- A newly subscribed follower executes the event currently on the key only if it has not expired.
- One managed trade per service and symbol. Binance, Bybit and KuCoin futures need One-way mode. Spot is long only; on spot a trailing stop replaces the fixed stop.
- Test mode validates with the exchanges' test endpoints (Kraken Futures and Bybit only check credentials) and keeps a paper position that must be closed manually.
