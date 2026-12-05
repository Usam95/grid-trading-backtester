# Bind candidate evidence across distinct development derivations

**Status:** Accepted
**Date:** 2026-12-05

Ticket 16 and Ticket 17 development dataset and execution identities describe different inputs and must remain distinct: Ticket 16 uses the strict 1-minute snapshot, while Ticket 17 uses its backend analysis snapshot resampled to 1-day records. Candidate decisions bind both artifacts through the same backend-owned project selection, source and range identities, Ticket 118 calendar, proposed symbol, Search family, trial, candidate configuration, and engine configuration; they then verify each artifact against its own declared derivation and data identities. Ticket 17 records its actual analysis source manifest, partitions, resampled-series identities, and derivation in a versioned per-symbol contract. The decision never compares Ticket 16 and Ticket 17 derived dataset or execution identities for equality, copies one identity onto the other, accepts a missing per-symbol contract, or relaxes economic gates. Ticket 17 cache identity and the new analysis-input contract are versioned so older evidence remains distinguishable and cannot qualify under this binding.
