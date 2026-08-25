# Documentation guide

## Preview the site

The documentation toolchain is isolated from the application dependencies. From
the repository root, use the pinned documentation requirements:

```powershell
.\.tools\uv-bootstrap\Scripts\uvx.exe `
  --from mkdocs==1.6.1 `
  --with-requirements docs\requirements.lock `
  mkdocs serve
```

Open the local address printed by MkDocs. Changes to Markdown are reloaded while
the preview runs.

## Verify the site

```powershell
.\.tools\uv-bootstrap\Scripts\uvx.exe `
  --from mkdocs==1.6.1 `
  --with-requirements docs\requirements.lock `
  mkdocs build --strict
```

Strict builds reject navigation and internal-link warnings. Generated output is
written to `site/` and must not be committed.

## Claim status

Every architecture page that discusses maturity must use one of these labels:

- **Implemented** — current code plus appropriate verification supports the claim.
- **Accepted design** — normative target, not yet proven operational.
- **Historical** — retained evidence that is not a current contract.

Do not infer implementation from an accepted specification, a UI shape, a mock,
a fixture, or a deployed process without behavioral evidence.

## Writing rules

- Use canonical domain vocabulary and link to the owning context glossary.
- Keep one authoritative definition; summarize and link instead of copying.
- Separate system building blocks from deployment profiles.
- Record hard-to-reverse choices as ADRs.
- Never include credentials, private keys, tokens, account identifiers, or
  sensitive operational endpoints.
- Update the relevant architecture view when a public boundary, authority,
  durable identity, lifecycle, or deployment topology changes.
