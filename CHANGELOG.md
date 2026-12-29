# Changelog

All notable changes to ZAPI Bridge are listed here.

## 0.5.0 — 2026-12-29

### Copy trading on hifas
- **Follow requests.** A follower outside the organization asks to follow a strategy, and the leader or the organization approves it. The follower's bridge then reads the strategy with its own follower tokens.
- **Device-bound follower tokens.** Each follow is bound to one device. On first use the bridge creates a device key that stays in its local `runtime/` folder, and every follower read is signed with it (`python3 zapi_bridge.py device link frq_...`, `--replace` to move to another device). A copied token alone is rejected by hifas, so a follower token cannot be shared or resold.
- **Confirm-only token.** With `public_confirm`, the bridge can also hold a separate confirm token (`hct_...`) that only posts confirmations to the strategy's public log.
- **Signed terms (attestation).** Before opening or following a strategy, the agent reads and signs the hifas copy-trading terms, published at https://hifas.app/v1/copy-trading/terms. When the terms change, reads return `HTTP 428` after the grace period until the agent accepts again.
- **History of 8 events.** `history_slots` defaults to 8 (and is at most 8). The follower adapts to the leader's ring size, so events published between two reads, such as a close, are recovered.
- **Country block.** hifas applies each exchange's restricted-country list to follow requests, follower tokens, reads and confirmations (`HTTP 451`). A restricted read or detected token sharing suspends a paid follow; the organization's copy-trading administrator confirms or clears the suspension, and without a decision within 24 hours it lifts.
- **Paid subscriptions.** Where hifas enables them, paid copy-trading subscriptions are paid by the agent through x402. For now they are paid **only in USDC on the Solana network**. The bridge holds no wallet and makes no payments.

### Trading
- **Per-subaccount permissions.** Per-subaccount `reader` / `trader` roles, market, symbol, notional and leverage scopes, N-of-M approval rules, isolated `credential_prefix` credentials and per-subaccount rate limits. The hifas ACL export includes each trader's scopes.
- **Managed trades.** Copy, mirror and direct trades place the stop loss, partial take profits and trailing stops on the exchange. If a stop cannot be placed, the position is closed. Trading profiles set defaults per trader or strategy.
- **Trading tab** in the local panel (English and Spanish) for profiles, protections and building order records.
- **Known risk disclosed:** a filled limit entry can be without a stop loss for up to one watch cycle. Market entries get their stop immediately.

### Leaders and stats
- **Leader automation.** A leader bridge can auto-copy its own manual trades, accept TradingView alerts or signed signals, and execute signals on the leader's own account. Daily loss and trade limits.
- **Copy controls.** Followers can mirror the leader's size, skip entries above a slippage limit, and stop or resume copying.
- **Verified stats.** The leader's signed track record can be published to a public append-only log on hifas and verified with `python3 zapi_bridge.py stats`.
- **Testnet lock.** `"testnet": true` keeps the bridge on test servers.
- **Exchanges tab** in the panel.

### Servers
- **Docker and VPS.** `Dockerfile`, `docker-compose.yml`, a systemd unit and VPS guides in English and Spanish ([docs/VPS_DEPLOY.md](docs/VPS_DEPLOY.md), [docs/VPS_DEPLOY.es.md](docs/VPS_DEPLOY.es.md)).

### Exchanges
- Binance Spot, Binance USDS-M Futures, Kraken Spot and Kraken Futures are supported.
- **Bybit (spot and futures), KuCoin (spot and futures) and Coinbase Spot: coming soon, disabled.** Their code is included, but they have not passed a real-money test yet, so this release keeps them turned off. Their services refuse to run with "not yet available, pending real-money verification", the panel shows them as "Coming soon", `check-keys` reports that they are not available yet, and their leader watchers do not start. Maintainers can enable them later with the `UNVERIFIED_ADAPTERS` constant in `bridge/exchanges.py`.

## 0.4.0 — 2026-12-28

- Binance USDS-M Futures, Kraken Spot and Kraken Futures adapters.
- Panel fixes for saving exchange server URLs.
