# Offline replay bundles

`gridlab.runtime.replay_bundle` builds and verifies a credential-free replay
directory from a stopped Paper or Testnet campaign. The `publish` and `download` commands use a local store. Azure publication requires separate pilot validation.

Run the module from the repository root with the project environment active.

```powershell
$env:PYTHONPATH="$PWD/gridlab/src"
python -m gridlab.runtime.replay_bundle --help
```

The command has four actions including `build`, `inspect`, `publish`, and `download`.
All sizes passed to `--budget-bytes` are bytes.

## Build

For `production_public` (the stopped Paper capture), `source` is the campaign
directory containing `runtime/`. The build reads opening state, per-symbol
market streams, ingress streams, terminal metadata, grants, and per-symbol
journals from there. `directory` must not already exist. The build identity is
read from the stopped campaign's grant record. Pass an explicit staging budget.

```powershell
python -m gridlab.runtime.replay_bundle build <paper-campaign> <bundle-dir> `
  --origin production_public --budget-bytes 1073741824
```

The Paper build identity is read from the campaign grant record. For Testnet,
`source` is the capture directory, `--database` is the local campaign journal,
and `--build` supplies the release build digest.

```powershell
python -m gridlab.runtime.replay_bundle build <testnet-capture> <bundle-dir> `
  --origin testnet --database <campaign-journal.sqlite3> `
  --build sha256:<64-lowercase-hex-digits> --budget-bytes 1073741824
```

Either origin may include a paired experiment manifest with `--experiment
<manifest.json>`. Build requires sealed, complete v2 capture streams and
terminal journal watermarks. It copies the sealed stream files, exports
watermark-bounded outcomes, checks journal watermarks again, assembles the
manifest, and runs the offline validator before writing `bundle.json`. The
stream parts are gzip encoded by the capture format. Build does not recompress
them. A failed build can leave an incomplete destination directory, but without
a valid final `bundle.json` it is not a publishable bundle. Build checks the
requested budget, with a hard maximum of 64 GiB.

## Inspect

Inspect validates the manifest identity and complete file inventory, rechecks
stream and outcome evidence, restores the initial state, and verifies terminal
reconciliation and campaign/build/generation bindings. `--expected` optionally
requires a particular `sha256:` bundle identity.

```powershell
python -m gridlab.runtime.replay_bundle inspect <bundle-dir>
python -m gridlab.runtime.replay_bundle inspect <bundle-dir> `
  --expected sha256:<bundle-identity>
```

The JSON report includes origin, campaign and build identity, per-symbol
counts and intervals, exclusions/issues, usable intervals, terminal holdings,
and outcome evidence. A valid bundle can still report incomplete or excluded
intervals. Validation does not make those intervals usable. No Paper simulator
is run against the bundle.

## Publish and download

`publish` validates a bundle and stores it in a private local directory. Its
arguments are the bundle directory, the separate store directory, and a
required total storage budget.

```powershell
python -m gridlab.runtime.replay_bundle publish <bundle-dir> <local-store> `
  --budget-bytes 2147483648
```

The command prints a content-derived `storage_identity` (`sha256:` plus a
digest). Preserve it for download. Repeating publication of identical bytes is
idempotent. Interrupted copies remain in `.staging` and can be resumed. Each
staged prefix is checked against its source and each completed member is
checked against its size and digest. The bundle is admitted to the catalogue
only after full inventory and offline validation. Published members are made
read-only. Source and store paths must not overlap.

Download takes a destination directory, store, exact storage identity, and a
required budget.

```powershell
python -m gridlab.runtime.replay_bundle download <download-dir> <local-store> `
  sha256:<storage-identity> --budget-bytes 2147483648
```

It verifies the catalogued source and identity, stages a private copy, validates
the copied bundle, then admits it at the destination. An interrupted staging
tree is retained for an idempotent retry. Destination and store must not
overlap.

## Storage semantics and limits

The local store records only verified bundles. Its SQLite catalogue tracks
publication time, an expiry time 30 days after publication, exact member
inventory, dependencies, and hold status. `expiry_eligible` reports whether a
verified bundle is eligible for expiry and protects held or unexpired bundles
and their transitive dependencies. It does not delete data. Retention cleanup
remains a separate policy responsibility.

The storage budget includes existing files under the local store and the bytes
being staged or downloaded, so retries and retained bundles consume capacity.
Budget exhaustion fails the operation while preserving staging evidence for a
later retry. The directory and catalogue checks reject linked paths and bundle
members, enforce private permissions where the platform supports them, and
verify digests before marking data durable. This local implementation does not
provide Azure Blob publication, remote least-privilege credentials, Azure
retention/hold enforcement, compression measurements, backup accounting, or
storage cost projections. Those remain separate pilot work.
