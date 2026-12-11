# Ticket 164 local integration — 2026-12-11

The merge joins main `e855568b912b7a70101402d0d32143094efff1ad` with the authoritative Ticket 164 tip `48f7d3d8cc689499b5f2c189372ac46ed9617c4e`. Git merged cleanly. The implementation includes the inherited Ticket 108 runtime work and retains the history of both branches. The integration fixes a restart fixture that lacked runtime limits and imports the missing `Sequence` annotation. Recovery branches retain both parent revisions.

The nine-module focused runtime selection and the isolated legacy fingerprint test passed. The complete baseline command passed locked dependency installation, package builds and version checking and stopped at a runtime dependency cycle in the architecture gate. Unchanged main separately fails the architecture gate on mutable `_VALID_REGIME_STATES`. The independent static quality check also failed with formatting, lint and type findings. Source and documentation diff checks passed, with whitespace findings confined to historical patch and diagnostic artifacts. The local merge is an integration checkpoint with the complete baseline still failing.

The latest recorded six-hour attempt used `e17a741` with configuration identity `sha256:17567ee17102b1fa69eb0517ba73c08de095e84e0bfa2371bb59896858e1`. Preview refused admission before START and authenticated STOP reconciled cleanly. Six-hour endurance remains unscored. The launch, run ID and file hashes are recorded in the [endurance report](../testnet/ticket-164-six-hour-endurance-report.md).

Operational evidence remains in the primary checkout's `.studio/testnet` and the original Ticket 164 worktree. The latter also contains protected local configuration. Retain the feature worktree until that evidence is verified in a perimeter-equivalent archive. The primary checkout's pre-existing ticket map edits have a byte-for-byte backup under `.scratch/ticket164-integration-local-20261211/`.

The next development streams are multi-symbol runtime coordination and Azure runtime reporting. Use a fully verified main baseline before treating either as qualified.
