# Paired engineering experiment and replay inputs

The v1 manifest carries a shared experiment ID, UTC window and one run
per origin. Its content identity binds both run definitions, including
opening state, policies, and declared differences. Retain the original
manifest next to the digest. Encode monetary and quantity values as exact
decimal strings and timestamps as UTC ISO 8601 strings. Use integer
microseconds for monotonic offsets and clock uncertainty.

Each symbol pair lists the production symbol first and the Testnet symbol
second. Record differing rules, fees, allocations, strategies and execution
assumptions in the two grid configurations. A comparison may attribute a
difference to market inputs only if it holds simulator policy, strategy,
rules and opening allocation constant. A comparison of simulated and actual
fills holds the submitted order terms, event window and Testnet feed fixed.
Record actual fills as reference outcomes with native execution identities.

## Capture fields

Records use `paired-replay-input/v1`. Every record carries grid ID, symbol,
market generation ID, durable journal position, monotonic receipt offset,
kind and the payload for its source codec. Preserve original exchange and
local receipt times, stream ID and sequence, codec version, and raw public
payload bytes with their digest. Store redacted private facts separately from
public inputs. Journal position determines processing order when source
timestamps agree or arrive out of order.

| Consumer | Capture fields | Recorded-order simulation | Strategy regeneration |
| --- | --- | --- | --- |
| Market ingress and reconciliation | Generation links, source sequences, payloads, REST cursor pages, duplicate and conflict outcomes, gap boundaries | Required | Required |
| Strategy warmup and signals | Full configured candle lookback, closed candles, corrections, enabled regime features and policy | Context | Required |
| Price and liquidity | Bridged depth snapshot and diffs, best bid and offer, exact trade prices, sizes, maker sides and aggregate ranges | Required by fill policy | Required |
| Clock and safety | Exchange and receipt stamps, clock samples and uncertainty, timer/deadline events, health, rules, control approvals and safety decisions | Required where fill eligibility depends on them | Required |
| Orders and allocation | Accepted order terms and order lifecycle, starting holdings, allocation, reservations, open orders, lots, fees and order timing | Required | Required as opening state and comparison outcomes |
| Adaptation | Grid plan epoch, strategy parameters, exact decision inputs, transition facts, prior state and policy version | Context | Required |
| Settlement | Redacted Testnet executions, cancel acknowledgements, venue IDs, fees and allocations | Reference outcomes | Reference outcomes |

A reusable segment starts at a durable journal boundary with the full grid
and account opening state, current timers and grid plan epoch, per-stream
cursors, and enough closed candles for every configured lookback. Depth
reconstruction starts with a snapshot and the first bridging update verified
against its sequence. Record explicit gaps and resume replay eligibility only
after a new independently verified opening boundary. The v1 validator checks
the identity, ordering and generation envelope. Payload capture and codec
completeness verification belong to the recorder and export tickets.

The payload wrapper carries a versioned codec name, a normalized JSON body
and a content digest. Use the existing runtime ingress serializer for complete
Paper ingress, including decision inputs beyond the canonical event. The
standalone canonical event codec also retains receipt time. Public market,
depth, reconciled trades, generation and incident records use their typed
connector records. Safety uses the typed clock and venue rules evidence.
Authenticated executions use the redacted execution or settlement projection.
Opaque bytes in evidence are carried as base64 with their source digest.
