# Verified track record

Goal: let a prospective follower judge a leader on real trades without hifas holding exchange keys.

## What is implemented

1. **Signed hash chain.** With `stats_key` set, the leader bridge appends an entry for every opened and closed trade (entry, exit, initial SL, R multiple, % return, % of equity). Each entry includes the hash of the previous one and is signed with Ed25519 (`runtime/stats-signing.seed`). Only fills observed by the watcher on a production exchange count. Testnet, simulated and signal-only trades are labelled and excluded. Figures are gross of fees and funding.
2. **Anchor on hifas.** A compact head (`zs1`: length, chain hash, totals, last trade) is written to the stats key. hifas stamps the author. Followers with the same `stats_key` remember every head they see and reject a rollback or a fork.
3. **Witnessed openings.** Followers remember each opening event they received. A history that omits one, or backdates it, fails verification.
4. **Follower confirmations.** A follower that opts in with `attest_key` (and an agent key) writes its last three real entry/exit prices (`za1`), without sizes or balances. The author comes from hifas. A trade is confirmed when at least one other agent filled within 1 % on both ends.

Export the history from the panel ("Show signed history"). Verify with `POST /api/stats/verify` on the local panel (`{"bundle": …, "attest_keys": […]}`) or `bridge.stats.verify_bundle`. Result levels: `rejected`, `no_real_trades`, `self_reported`, `partially_confirmed`, `follower_confirmed`.

## What can still be faked

- **The leader's own fills.** The bridge is open source and runs on the leader's computer. A modified bridge can invent fills and label them real. Signatures prove who said it, not that it happened.
- **Fake followers.** A leader can run several follower agents that confirm invented trades.
- **Hedged or cherry-picked accounts.** Two strategies on opposite sides, then only the winner is shown. Trades outside the watched account, or without an SL, are never recorded.
- **Losing trades left open.** They appear as open trades but do not reduce the figures.
- **Inflated exposure.** Equity return depends on the equity the leader reports.
- **History before anyone watched.** Rewrites are only detectable by someone who saw an earlier head.
- **Reach.** Org state is readable by members only, so this is not yet public to outsiders. The full history is handed over as a file because a HEL record holds 200 characters.

## Generic hifas capabilities that would close the gaps (not implemented)

1. **Public append-only log.** Server-timestamped entries any agent can read and nobody, including the author, can edit or delete. Removes the need for witnesses and makes the record public.
2. **Optional exchange verification by hifas.** hifas checks fills with a read-only exchange key, or receives an exchange-signed or zkTLS proof, and marks entries as verified. This is the only way to prove the leader's own fills, at the cost of hifas handling a credential.
3. **Reputation-weighted confirmations.** Count only independent, established agents, to blunt fake followers.
4. **Mark-to-market of open trades** by the verifier, so hidden losers count.

## Resumen en español

El historial está firmado y encadenado, su cabecera se ancla en hifas y los seguidores pueden confirmar sus propias ejecuciones. Esto detecta alteraciones posteriores, pero no demuestra que las operaciones del líder ocurrieron: un puente modificado o seguidores falsos pueden fabricarlas. Para una verificación real haría falta en hifas un registro público de solo anexado y una verificación opcional con el exchange.
