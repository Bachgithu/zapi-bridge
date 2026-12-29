# Testnet guide: first tests with fake money

Español: [TESTNET_GUIDE.es.md](TESTNET_GUIDE.es.md)

To run these tests on your own VPS instead of your computer, set up the server first with [VPS_DEPLOY.md](VPS_DEPLOY.md), keep `"testnet"` enabled, and use the SSH tunnel to open the panel.

The bridge has only been tested against simulated exchanges. Run this guide before using real funds.

## Available environments

| Exchange | `testnet` profile | REST | Watcher WebSocket |
|---|---|---|---|
| Binance Futures | `testnet` (default) | `https://testnet.binancefuture.com` | `wss://fstream.binancefuture.com/ws/<listenKey>` |
| Binance Futures | `demo` (recommended) | `https://demo-fapi.binance.com` | `wss://demo-fstream.binance.com/private/ws` |
| Binance Spot | `testnet` (default) | `https://testnet.binance.vision` | `wss://ws-api.testnet.binance.vision/ws-api/v3` |
| Binance Spot | `demo` | `https://demo-api.binance.com` | `wss://demo-ws-api.binance.com/ws-api/v3` |
| Kraken Futures | `demo` (default) | `https://demo-futures.kraken.com` | `wss://demo-futures.kraken.com/ws/v1` |
| Kraken Futures | `validate` | `https://futures.kraken.com`, validation only | read only |
| Kraken Spot | `validate` | `https://api.kraken.com`, `validate=true` only | read only |
| Bybit Spot and Futures *(coming soon, disabled)* | `testnet` (default) | `https://api-testnet.bybit.com` | `wss://stream-testnet.bybit.com/v5/private` |
| Bybit Spot and Futures *(coming soon, disabled)* | `demo` | `https://api-demo.bybit.com` | `wss://stream-demo.bybit.com/v5/private` |
| KuCoin Spot and Futures *(coming soon, disabled)* | `validate` | production, `/test` endpoints only | read only |
| Coinbase Spot *(coming soon, disabled)* | `validate` | production, `/orders/preview` only | read only |

- Binance moved its futures testnet to **Demo Trading**. The old `testnet.binancefuture.com` API still answers, but the website redirects to `demo.binance.com` and Binance now documents `demo-fapi.binance.com`.
- **Kraken decommissioned `demo-futures.kraken.com`.** Its replacement is only for qualified clients through Kraken's API team. The setting remains, but use `validate` for now.
- Kraken Spot has no testnet. Orders are validated by Kraken and never placed.

Two different switches: `testnet` chooses **where** orders go; `test_mode` chooses **whether** they are placed. For a full rehearsal use `testnet` on and `test_mode: false`.

## 1. Prepare

- Two hifas agents in the same organization, with the HEL 5.0.0 tool authorized. The leader needs its agent key; an `hbr_` token cannot publish.
- Two separate Binance Demo accounts (two Binance accounts), one per side. Two keys of the same account do not work: the follower refuses a symbol that already has a position.
- In each demo account set futures to **one-way mode** and create an HMAC API key under API Management.
- Use a fresh strategy name. Events are written to the real hifas organization, so make sure no live bridge follows that name.

## 2. Create separate folders

Run everything from the unzipped bridge folder. On Windows use `py` instead of `python3`. Never reuse your live folder or its `.env`.

```bash
mkdir test-leader test-follower
```

Save this as `test-leader/config.local.json`, with your own hifas ids:

```json
{
  "packaged": true,
  "organization_id": "org_...",
  "place_id": "pl_...",
  "tool_id": "ht_...",
  "tool_version": 1,
  "definition_hash": "...",
  "services": ["servicio_binance_futures", "servicio_test_copy"],
  "service_adapters": {
    "servicio_binance_futures": {
      "adapter": "binance_futures",
      "allowed_symbols": ["BTCUSDT"],
      "max_notional_usdt": 5000,
      "max_leverage": 5,
      "test_mode": true
    }
  },
  "max_writes_per_minute": 10,
  "max_writes_per_hour": 100,
  "watch_interval": 10,
  "agent_id": "ag_LEADER",
  "leader": {
    "strategies": {
      "servicio_test_copy": {
        "service": "servicio_binance_futures",
        "watch": true,
        "signals": ["api"],
        "default_risk_pct": 0.5,
        "stats_key": "servicio_test_stats"
      }
    }
  }
}
```

And this as `test-follower/config.local.json`:

```json
{
  "packaged": true,
  "organization_id": "org_...",
  "place_id": "pl_...",
  "tool_id": "ht_...",
  "tool_version": 1,
  "definition_hash": "...",
  "services": ["servicio_binance_futures", "servicio_test_copy"],
  "service_adapters": {
    "servicio_binance_futures": {
      "adapter": "binance_futures",
      "allowed_symbols": ["BTCUSDT"],
      "max_notional_usdt": 5000,
      "max_leverage": 5,
      "test_mode": true
    }
  },
  "max_writes_per_minute": 10,
  "max_writes_per_hour": 100,
  "watch_interval": 10,
  "agent_id": "ag_FOLLOWER",
  "copy_trading": {
    "leader_agent_id": "ag_LEADER",
    "strategies": {
      "servicio_test_copy": {
        "target_service": "servicio_binance_futures",
        "sizing_mode": "mirror_leader",
        "max_risk_pct": 2,
        "stats_key": "servicio_test_stats"
      }
    }
  }
}
```

Create a `.env` in each folder with that side's keys:

```
HIFAS_BRIDGE_AGENT_KEY="..."
BINANCE_FUTURES_API_KEY="..."
BINANCE_FUTURES_API_SECRET="..."
```

## 3. Lock both folders to the testnet

```bash
python3 zapi_bridge.py --home test-leader testnet enable --binance-futures demo --execute
python3 zapi_bridge.py --home test-follower testnet enable --binance-futures demo --execute
python3 zapi_bridge.py --home test-leader testnet check
python3 zapi_bridge.py --home test-follower testnet check
```

`--execute` turns off `test_mode` only for test servers. With the lock on, a production URL in `.env` is refused (`blocked_testnet`) and Kraken Spot cannot leave validation mode. Continue only when `check` prints `"ok": true`.

## 4. Start

Terminal 1, follower:

```bash
python3 zapi_bridge.py --home test-follower activate
python3 zapi_bridge.py --home test-follower watch --live
```

Terminal 2, leader panel:

```bash
python3 zapi_bridge.py --home test-leader activate
python3 zapi_bridge.py --home test-leader ui --port 8790
```

In the panel, test the connection in **Exchanges**. Then start live watching from the panel. In **Trading** the strategy should show as active and "real time".

## 5. Manual trade

1. In the leader's Binance Demo, open a small BTCUSDT long at market and add an SL and a TP within 10 seconds. Keep the risk near 0.5 % so the size stays under 5000 USDT.
2. Within about 15 seconds the follower's account shows the same trade, scaled to its equity, with SL and TP.
3. Move the SL closer to price. The follower's SL moves.
4. Close half, then the rest. The follower closes and no orders remain.

## 6. Signals

In **Trading → Leader mode** press **Create key API**. Save this as `signal_test.py`:

```python
import getpass, hashlib, hmac, json, sys, time, urllib.request, urllib.error, uuid

key = getpass.getpass("API key: ")
path, ts, nonce = "/v1/signals/servicio_test_copy", str(int(time.time())), uuid.uuid4().hex
body = sys.argv[1].encode()
mac = hmac.new(key.encode(), f"{ts}\n{nonce}\n{path}\n".encode() + body, hashlib.sha256).hexdigest()
req = urllib.request.Request("http://127.0.0.1:8788" + path, body,
                            {"X-ZAPI-Timestamp": ts, "X-ZAPI-Nonce": nonce, "X-ZAPI-Signature": mac})
try:
    print(urllib.request.urlopen(req).read().decode())
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode())
```

Adjust the prices to the current BTC price (SL about 2 % below, TP about 4 % above):

```bash
python3 signal_test.py "{\"symbol\":\"BTCUSDT\",\"side\":\"buy\",\"sl\":80000,\"tp\":120000}"
python3 signal_test.py "{\"symbol\":\"BTCUSDT\",\"action\":\"move_stop\",\"sl\":85000}"
python3 signal_test.py "{\"symbol\":\"BTCUSDT\",\"side\":\"close\"}"
```

The trade opens on the leader's account and then on the follower's, once each. A signal without `sl` is refused. To try TradingView, enable it in the panel and follow LEADER_AUTOMATION.md.

## 7. Review

- Each decision is in `runtime/audit.jsonl` inside each folder.
- **Show signed history** lists the trades as `testnet`, excluded from the figures.
- Optional public rehearsal: replace `stats_key` with `"public_stats": true` on the leader (founder only) and, after the first trade, set `"public_stats_log"`, `"public_confirm": true` and `"public_confirm_testnet": true` on the follower. That log is public and **permanent**, and uses one of the organization's 20 logs. Verify with `python3 zapi_bridge.py stats plog_…`. A follower using an `hbr_` token also needs `HIFAS_BRIDGE_CONFIRM_TOKEN` (see VERIFIED_STATS.md).

## 8. Finish

Close every position, then:

```bash
python3 zapi_bridge.py --home test-leader stop
python3 zapi_bridge.py --home test-follower stop
```

Delete the demo API keys. Do not carry this configuration or `runtime/` over to real trading.

## Other exchanges

- **Binance Spot:** use `servicio_binance` with `"adapter": "binance_spot"` (no `max_leverage`), `BINANCE_API_KEY` / `BINANCE_API_SECRET` and `--binance-spot demo`. `testnet.binance.vision` has no trading screen, so manual auto-copy needs `demo` or orders sent by API. Long only.
- **Kraken:** use `servicio_kraken_spot` (`allowed_pairs`) or `servicio_kraken_futures` with `max_notional_usd`, and `--kraken-futures validate`. These use real keys against production, but orders are only validated. The watcher reads real trades there, so keep followers on a testnet.
- **Bybit, KuCoin, Coinbase (coming soon, disabled in v0.5.0):** use `servicio_bybit_futures` and the other services from `config.example.json`. `--bybit demo` picks Bybit Demo Trading. KuCoin has no sandbox and Coinbase's is static, so they only validate.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `blocked_testnet` | `.env` points to production. Use a separate folder. |
| `-2015` or invalid key | Real key, or a key from another environment. |
| `blocked_risk` … máximo del servicio | Raise `max_notional_usdt` or lower the risk. |
| `skipped_below_min_notional` | BTCUSDT futures needs about 100 USDT. Raise the risk slightly. |
| `blocked_foreign_position` | Close the existing position or use another account. |
| `skipped_no_stop` | Add the SL within 10 s or raise `group_window_s`. |
| `leader_entry_not_published` | The leader's own entry failed; the previous line says why. |
| HTTP 451 | Binance is unavailable from your region. |
