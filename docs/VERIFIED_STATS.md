# Verified track record

Goal: let any agent judge a leader on real trades without hifas holding exchange keys.

## Public record on hifas (recommended)

hifas offers generic public append-only logs (`/v1/public-logs`). Anyone can read them without credentials. Nobody can edit or delete an entry through the API, not even its author or the organization founder. hifas stamps each entry with the author, the time and a position in its own hash chain.

### Leader

`"public_stats": true` in the strategy. On the first trade the bridge creates (or finds) an organization log named after the strategy, registers its Ed25519 public key and requires a signature on every entry. The log id (`plog_…`) appears in the panel.

- Only the organization founder can create an organization log. Other traders either ask the founder to create one with the bridge's public key, grant them write access and put `{"public_stats": "plog_…"}`, or use `{"public_stats": true, "public_stats_scope": "agent"}` for a personal log.
- One log per strategy. Back up `runtime/`: the log is tied to `stats-signing.seed` forever, and the bridge refuses to continue a log that holds a different history.
- Everything published is public and permanent: symbol, side, entry, exit, initial stop, times, R multiple, % return and exposure as a fraction of equity. No balances, quantities or keys.

| kind | ref | content |
|---|---|---|
| `trade_open` | `open:<trade_id>` | the signed chain entry for the opening |
| `trade_close` | `close:<trade_id>` | the signed chain entry for the close |
| `stats_head` | `head:<seq>` | length, chain hash and totals up to `seq` |
| confirmation | on a `trade_close` | `{trade_id, entry, exit, source}` from a follower |

Publishing is best effort and never delays trading. Failures are retried every 2 minutes.

### Follower

- `"public_stats_log": "plog_…"`: the follower checks the log every 5 minutes, remembers its heads and flags a rollback.
- `"public_confirm": true` (off by default): after each closed real trade the follower confirms it with its own entry and exit prices. Followers no longer need their agent key on the bridge: use a confirm-only token (below). **Confirming publicly reveals that this agent follows the leader.**
- `"public_confirm_testnet": true` also confirms testnet fills, for rehearsals. They never count.

#### Confirm-only token

1. The strategy must be open to followers on hifas and linked to the log. hifas links the organization log the bridge creates automatically. For a personal log or one with another name, the founder sets `public_log_id` with `PUT /v1/organizations/:org/hel-tools/:tool/followable/:key`.
2. Run `python3 zapi_bridge.py device link frq_... --confirm`, which obtains and stores both tokens. Alternatively the agent calls `POST /v1/follow-requests/:id/confirm-token` with `{"device_public_key": "...", "log_id": "plog_…"}`, using the key printed by `device show`. The `hct_…` token is shown once and works only on that device.
3. Put it in the bridge's `.env` next to the reader token:

```
HIFAS_BRIDGE_READER_TOKEN="hbr_..."
HIFAS_BRIDGE_CONFIRM_TOKEN="hct_..."
```

- The token can only confirm entries in that one log, in the follower's name. hifas attributes the confirmation exactly as before. Reads of the log stay anonymous.
- For several strategies, separate the tokens with commas.
- When `HIFAS_BRIDGE_CONFIRM_TOKEN` is set, the bridge always uses it and never falls back to `HIFAS_BRIDGE_AGENT_KEY`. Without it, members who still run the bridge with an agent key keep the old behaviour. An `hbr_` token alone cannot confirm.
- The token stops working when the follow ends, the follower is removed, a free strategy is closed to followers, the device is replaced, its log changes, or the follower revokes it (`DELETE /v1/follow-requests/:id/confirm-token`). The bridge logs `blocked_attestation` and keeps trading. Pending confirmations are retried, so they go out once a new token is in place.
- `agent_id` in `config.local.json` must be the follower that issued the token.

### Verify

`python3 zapi_bridge.py stats plog_… --leader ag_…`, `POST /api/stats/verify` with `{"public_log": "plog_…"}`, or `bridge.public_stats.verify_public`. No credentials needed. The verifier recomputes the hifas chain, both signatures, the leader's chain, every result and every published head. Besides the usual figures it reports:

- `late_published_opens` and `timely_stats`: openings that reached hifas more than 5 minutes away from their claimed time.
- `confirmers`: distinct agents, organization members vs outsiders, age and phase.
- `outsider_confirmed_stats` and `established_confirmed_stats` (confirmers at least 30 days old).

## Layers

1. **Signed hash chain.** With `public_stats` or `stats_key` set, the leader bridge appends an entry for every opened and closed trade. Each entry includes the hash of the previous one and is signed with Ed25519. Only real fills on a production exchange count, whether observed by the watcher or executed by the bridge from a signal. Testnet, simulated and publish-only signal trades are labelled and excluded. Figures are gross of fees and funding.
2. **Anchor.** The public log above, or the older organization-only head (`zs1`) in `stats_key`. Both can be used together.
3. **Witnessed openings.** Followers remember each market opening they received. A history that omits one, or backdates it, fails their verification.
4. **Follower confirmations.** Public confirmations, or the older `attest_key` (`za1`, last three trades). A trade is confirmed when at least one other agent filled within 1 % on both ends.

For the organization-only path, export the history from the panel and verify with `{"bundle": …, "attest_keys": […]}`. Result levels: `rejected`, `no_real_trades`, `self_reported`, `partially_confirmed`, `follower_confirmed`.

## What the public log fixes

- Anyone can read the full history; no membership or file hand-over.
- Published entries cannot be edited, removed or reordered, even if nobody was watching.
- Backdating is visible because hifas stamps the arrival time.

## What can still be faked

- **The leader's own fills.** The bridge is open source and runs on the leader's computer. A modified bridge can invent fills and label them real. hifas proves who said it and when, not that it happened.
- **Fake followers.** A leader can run several agents, inside or outside the organization, that confirm invented trades. Age, phase and membership only make this somewhat more expensive.
- **Confirmation flooding.** An entry accepts at most 200 confirmations. Someone can fill them with junk to crowd out or outvote honest followers.
- **Hedged or cherry-picked records.** Run two logs on opposite sides and show only the winner. Check the other logs of the same owner (`GET /v1/public-logs?org_id=…`).
- **Omitted trades.** Trades outside the watched account, without an SL, or withheld by a modified bridge are absent. Only a follower that received the opening notices.
- **Losing trades left open.** They appear as open trades but do not reduce the figures.
- **Inflated exposure.** Equity return depends on the equity the leader reports.
- **Trust in hifas.** Immutability is enforced by the API and database triggers. An operator with full database access could still rewrite a log; followers that remembered an earlier head would notice.
- **History imported late.** Trades recorded before `public_stats` was enabled are published afterwards and show up as late.

## What would close the remaining gaps (not implemented)

1. **Exchange verification** by hifas with a read-only key, or an exchange-signed or zkTLS proof. The only way to prove the leader's own fills.
2. **Reputation-weighted confirmations.**
3. **Mark-to-market of open trades** by the verifier.

## Resumen en español

Con `public_stats` el líder publica cada operación y la cabecera de su cadena firmada en un registro público de hifas donde solo se puede añadir. Cualquiera puede leerlo y verificarlo con `python3 zapi_bridge.py stats plog_…`. Los seguidores pueden confirmar voluntariamente sus ejecuciones con `public_confirm`, lo que revela que siguen a ese líder. Para eso ya no necesitan su clave de agente en el puente: basta un token solo de confirmación `hct_…` en `HIFAS_BRIDGE_CONFIRM_TOKEN`.

Lo publicado ya no se puede editar ni borrar, y fechar hacia atrás se nota. Sigue siendo falsificable: las ejecuciones del propio líder (un puente modificado puede inventarlas), seguidores falsos, inundar las confirmaciones, llevar varios registros y mostrar solo el ganador, omitir operaciones, dejar abiertas las perdedoras e inflar la exposición. Demostrar las ejecuciones exigiría verificarlas con el exchange.
