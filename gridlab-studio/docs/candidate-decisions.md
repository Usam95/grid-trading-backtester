# Candidate decisions and preparation-only handoff

Candidates reviews the complete backend Search family. The backend checks the
bound standalone Ticket 16 artifact, sealed Ticket 17 artifact, benchmark,
methodology, economic gates, inspection inventory and immutable input identities
before ranking survivors. The browser displays that order and those reasons.

The ranking policy uses the declared 0.0025 absolute return equivalence band,
anchored at the highest remaining median return, then drawdown, worst quarter,
effective order exposure, gross quote turnover, geometric spacing and immutable
configuration identity. Ranking metrics come from the selected candidate's
rolling development executions. Missing metrics are unavailable, never zero.

## Inspection inventory

The Studio database owns the registry. A Search ledger alone does not establish
complete research history. The inventory includes durable Search, benchmark,
experiment, legacy and candidate-reference sources, plus explicitly reviewed
external and manual inspections. Nonexecuted structural rejections are retained
without being counted as inspected economic results.

Create an inventory draft against an existing database:

```powershell
python tools/inspect_ticket60_exposure.py --database PATH_TO_EXISTING_DB --project PROJECT_ID --family FAMILY_ID
```

The output includes a `review_manifest_template`. Save that template as a
separate JSON file and review the discovered inventory. Supply a reviewer
identity, an aware review timestamp, traceable mappings for unresolved records,
the complete manual-inspection list and its exact IDs, and the explicit statement
about other sources. Keep the generated inventory identity and complete list of
discovered IDs. Unknown or omitted history must remain unresolved.

Register only an actually completed review:

```powershell
python tools/inspect_ticket60_exposure.py --database PATH_TO_EXISTING_DB --project PROJECT_ID --family FAMILY_ID --reviewed-manifest REVIEWED_MANIFEST.json --register
```

Draft mode does not register coverage; opening the existing Studio store may
migrate or backfill derived caches. Registration validates the review against
current durable metadata. A browser request cannot assert completeness. Source
changes invalidate old coverage, and selection records retain the exact
inspection snapshot and DSR calculation they used. Software tests use isolated,
explicitly synthetic inventories and do not establish production coverage.

## Handoff authority

Set `GRIDLAB_HOLDOUT_DATABASE` only to the existing canonical Ticket 103 database.
Missing, invalid or uninitialized authority is reported as unavailable. The
application never creates a replacement holdout authority by default.

Preparation re-resolves the selected artifacts, verifies the exact source
interval's metadata and integrity, and checks reviewed historical exposure and
family consumption. The canonical holdout writer lock remains held through the
Studio persistence transaction. A final evidence check inside the Studio writer
transaction rejects a changed inventory or artifact set before saving.

The resulting content-identified manifest records verified source metadata and
immutable artifact identities. It is development-only preparation. It is not a
sealed holdout evaluation bundle, package admission, qualification or a runtime
start. Retries and refresh restore the same immutable record; integrity failures
prevent restoration under an old identity.

Ticket 118's current reserved `[2026-02-01, 2026-12-01)` interval remains exposed
under Ticket 114. Registering an inspection inventory cannot change that exposure
finding. The current campaign can therefore remain blocked even when the
software workflow and its positive isolated tests are complete.

## Verification

`pnpm run test:browser` includes the normal browser contracts and the isolated
Ticket 60 configuration. `playwright.ticket60.config.ts` runs a separate local
test server with synthetic upstream evidence and a temporary SQLite database;
its adapter is never loaded by the normal Studio launcher. Policy, source
integrity, persistence, lifecycle locking and corruption tests complement the
browser selection and refresh cases. They are software evidence, not market
profitability or promotion evidence.
