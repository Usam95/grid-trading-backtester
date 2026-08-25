# 11. Risks and technical debt

**Status:** living summary; verify ticket state before using it for planning

## Current material risks

| Risk | Consequence | Required response |
| --- | --- | --- |
| Research panel provenance is incomplete in the currently documented main state | Candidate/promotion decisions cannot rely on every required research section | Preserve the fail-closed gate until backend-owned panel evidence is complete and verified |
| Full Azure online environment is not established by repository design documents alone | Production-Data Paper Run, Testnet Run, recovery, or live-trading claims could be overstated | Require deployment-acceptance and runtime evidence |
| Initial VM and attached disk are one failure domain | Runtime interruption after host or disk loss | Verified off-machine recovery points and tested frozen restoration |
| Online/live authority is safety-critical | Incorrect coupling could submit unintended commands | Mode-isolated stores, credentials, adapters, commands, and explicit activation |
| Documentation may summarize proposed design as current behavior | Maintainers and operators could make unsafe assumptions | Apply status labels and review architecture pages with implementation changes |

## Known architectural debt

- Detailed accepted decisions are distributed across specifications; concise ADRs
  have not yet been created for every hard-to-reverse choice.
- Some legacy architecture images remain as historical assets and may not reflect
  the canonical `gridlab`/typed Studio/online-runtime boundary.
- Publishing automation and automated external-link checking are not included in
  the initial documentation-site milestone.

Ticket files and the implementation map remain authoritative for exact blocking
edges and acceptance evidence.
