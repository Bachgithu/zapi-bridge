# Bybit, KuCoin and Coinbase (coming soon, disabled)

> **Coming soon (disabled in v0.5.0).** The Bybit, KuCoin and Coinbase adapters are included in the source but **turned off** until they pass a real-money test. Their services refuse to run with "not yet available, pending real-money verification", the panel shows them as **Coming soon**, `check-keys` does not contact them, and their leader watchers do not start. Binance (spot and futures) and Kraken (spot and futures) are available.
>
> For maintainers: the only switch is the constant `UNVERIFIED_ADAPTERS` in `bridge/exchanges.py`. Remove an adapter from that tuple to enable it after its real-money verification. There is no environment variable, configuration key or panel option that turns these adapters on.

> Verified with mocked private responses and live **public** endpoints only. No authenticated order has been placed. Follow [the low-amount live test](PRUEBA_REAL_MONTO_BAJO.es.md) (Spanish) before relying on these adapters.

| Adapter | Market | Quotes | SL / TP on the exchange | Trigger | Margin |
|---|---|---|---|---|---|
| `bybit_spot` | Bybit V5 spot | USDT, USDC | `tpslOrder`: SL **or** TP, not both | last | n/a |
| `bybit_futures` | Bybit V5 USDT linear perpetuals | USDT | Conditional market orders, reduce-only, `closeOnTrigger` | last, mark, index | isolated, cross (account-wide) |
| `kucoin_spot` | KuCoin classic spot | USDT, USDC | Stop order: SL **or** TP, not both | last | n/a |
| `kucoin_futures` | KuCoin USDT perpetuals | USDT | SL is a `closeOrder` stop; TPs are reduce-only stops | last, mark, index | isolated, cross |
| `coinbase_spot` | Coinbase Advanced Trade spot | USD, USDC, USDT | SL+TP: `trigger_bracket_gtc`; SL alone: stop-limit; TP alone: limit | last | n/a |

All five support market and limit entries (GTC, IOC, FOK and post-only; KuCoin Futures has no FOK), the slippage guard, `mirror_leader`, `risk_pct` and `equity_pct` sizing, stop/resume copying, leader daily limits and the leader watcher. None supports trailing stops. Auto-breakeven needs a TP next to the SL, so it is unavailable on Bybit Spot and KuCoin Spot.

An explicitly requested unsupported option rejects the order; one inherited from a profile is skipped. On Bybit Spot and KuCoin Spot, followers keep the stop and drop the take profits; they still exit when the leader's take profit fills.

## Credentials (`.env`)

```
BYBIT_API_KEY="..."
BYBIT_API_SECRET="..."
KUCOIN_API_KEY="..."
KUCOIN_API_SECRET="..."
KUCOIN_API_PASSPHRASE="..."
COINBASE_API_KEY="organizations/.../apiKeys/..."
COINBASE_API_SECRET="<PEM private key on one line, with \n between lines>"
```

- Bybit spot and futures share one key. KuCoin futures use the KuCoin key unless `KUCOIN_FUTURES_API_KEY`, `KUCOIN_FUTURES_API_SECRET` and `KUCOIN_FUTURES_API_PASSPHRASE` are set.
- `KUCOIN_API_KEY_VERSION` is `3` by default; set `2` for an older key. The passphrase is always sent encrypted (HMAC-SHA256).
- Coinbase needs a CDP Secret API Key with the **ECDSA** algorithm. Each request carries a fresh ES256 JWT. The PEM may be on one line with `\n` escapes or pasted over several lines. Ed25519 keys are refused.
- Subaccounts prefix the same names, e.g. `SUB_A_KUCOIN_API_PASSPHRASE`.

## Read-only key check

```
python zapi_bridge.py check-keys --exchange bybit|kucoin|coinbase|all [--prefix SUB_A] [--json]
```

It sends only signed GET requests to a fixed allowlist (key permissions, balances, account mode). It never places orders or prints secrets. Exit codes: `0` ok, `2` error, `3` the key can withdraw or transfer funds. The **Test connection** button in the Exchanges tab runs the same check.

## Configuration and symbols

Symbols are written without separators (`BTCUSDT`, `ETHUSD`) and quantities are in the base asset. The bridge maps them to `BTC-USDT` or `XBTUSDTM` and converts KuCoin contracts.

```json
"servicio_bybit_futures": {"adapter": "bybit_futures", "allowed_symbols": ["ETHUSDT"],
  "allowed_sides": ["BUY", "SELL"], "allowed_order_types": ["MARKET", "LIMIT"],
  "max_notional_usdt": 25, "max_leverage": 2, "allow_reduce_only": true, "test_mode": true}
```

Spot adapters take the same keys without `max_leverage` and `allow_reduce_only`. `max_notional_usdt` is in the quote currency. Plain order: `{"symbol":"ETHUSDT","side":"BUY","type":"LIMIT","quantity":"0.01","price":"1500"}`. Optional: `timeInForce`, `leverage`, `reduceOnly`; `notional_usdt` on market orders can only raise the checked value.

## Exchange notes

- **Bybit.** Unified Trading Account and One-way mode. The margin mode applies to the whole account: the current mode is kept unless one is requested, and it is only switched while there are no open positions or orders. Portfolio margin is refused. Spot conditional orders have no direction field; Bybit infers it from the market price.
- **KuCoin.** Classic accounts and One-way mode. KuCoin limits the total of reduce-only orders, so the futures stop always closes the whole position. If a close is refused, protections are cancelled, the close is retried and any remainder is protected again. On spot, KuCoin does not document how a triggered stop links to the resulting order. The bridge looks it up by id, client id and then a matching market sell; if none is found and the coins are gone, the stop is recorded as filled at the stop price.
- **Coinbase.** A stop alone is a stop-limit with its limit 1% below the trigger, and Coinbase does not guarantee bracket execution in fast markets, so a gap can leave the position open. Brackets are placed after the fill, as on the other exchanges.
- **Coinbase futures are not supported.** INTX perpetuals through the Advanced Trade API were retired on 1 October 2026 and moved to a separate Deribit-powered gateway. The US (CFM) futures still on the API are exchange-listed, region-restricted contracts with their own sessions and are outside this adapter.

## Leader watcher

| Adapter | Stream | REST fallback |
|---|---|---|
| Bybit | `wss://stream.bybit.com/v5/private`, `order.spot` / `order.linear` | `/v5/order/realtime`, `/v5/order/history`, `/v5/position/list` |
| KuCoin Spot | token from `POST /api/v1/bullet-private`; `tradeOrdersV2`, `advancedOrders` | active and done orders, stop orders |
| KuCoin Futures | token from `POST /api/v1/bullet-private`; `tradeOrders`, `advancedOrders` | positions, orders, stopOrders, recentDoneOrders |
| Coinbase | `wss://advanced-trade-ws-user.coinbase.com`, `user` | `/orders/historical/batch` |

The bullet token is the only POST the watcher makes; it only opens a stream. As elsewhere, trades without a stop are not published. A plain stop order on the Coinbase stream, and a Bybit Spot conditional order without a reference price, are read as a stop loss. Followers trade the symbol the leader publishes, so a Coinbase leader on USD pairs should map them with `symbol_map`, and a Coinbase follower needs the leader to publish a pair Coinbase lists.

## Test mode and testnet

- Bybit has no validation endpoint, so `test_mode` checks locally. With testnet on, Bybit uses `https://api-testnet.bybit.com`, or `https://api-demo.bybit.com` with `testnet enable --bybit demo`. Those hosts are refused outside testnet mode.
- KuCoin has no sandbox and Coinbase's sandbox returns static responses, so both are validate-only in testnet mode. KuCoin uses its `/test` order endpoints (spot stops are checked locally) and Coinbase uses `/orders/preview`.
