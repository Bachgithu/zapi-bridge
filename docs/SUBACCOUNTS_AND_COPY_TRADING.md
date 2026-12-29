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

## Model 2 (Own Subaccounts / Team Desk): Per-Subaccount Roles & Local Mirroring

For managing your own multiple exchange subaccounts or a multi-trader desk:

- Set `owner_agent_id` (full permissions across all subaccounts).
- Define `subaccounts` in `config.local.json`:
  - `credential_prefix` (e.g. `SUB_CLIENT_A`): reads `SUB_CLIENT_A_BINANCE_API_KEY` / `SUB_CLIENT_A_BINANCE_API_SECRET` from `.env`. **Fail-closed**: never falls back to global keys.
  - `agents`: unlimited `ag_...` entries with `role: "reader"` (read-only) or `role: "trader"` scoped by `markets` (`spot`/`futures`), `allowed_symbols`, `allowed_sides`, `max_notional_usdt`, `max_leverage`.
  - `approval_rule`: configurable `min_approvals` (1, 2, 3-of-5, etc.), `require_owner`, `owner_bypass`.
  - `mirror_strategies`: optional local fan-out with `risk_pct` / `equity_pct` and per-subaccount rate limits (`rate_limit_scope: "per_subaccount"`).
- Export the matching hifas ACL payload from the panel (`GET /api/hifas-acl-export`) and apply it via `PUT /v1/organizations/:org/hel-tools/:tool/acl`.

## Protected Trades

On both models the stop loss is placed on the exchange and is required by default. Partial take profits, breakeven, trailing stops, trading profiles and the `zt1` event format are described in [MANAGED_TRADES.md](MANAGED_TRADES.md).
