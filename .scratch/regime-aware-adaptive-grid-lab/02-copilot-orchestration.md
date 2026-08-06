# Copilot orchestration guide

## Roles

### Orchestrator

Use a strong reasoning model, such as Sonnet 5, as the sole orchestrator.

Responsibilities:

- Read `AGENTS.md`, `CONTEXT-MAP.md`, linked domain contexts, the parent epic, and the selected child ticket.
- Inspect the current working tree before delegating.
- Select only tickets whose blockers are complete.
- Give the implementation agent the exact ticket, relevant files, acceptance criteria, and verification commands.
- Keep existing user changes intact.
- Review the implementation diff for scope drift and architectural violations.
- Run focused tests, then the appropriate baseline verification.
- Reject shape-only evidence for domain-critical behavior.
- Update the ticket status and append evidence only after verification.

### Implementer

Use GPT-5.4 mini for narrow, ticket-bounded implementation tasks.

Responsibilities:

- Implement only the assigned ticket.
- Follow repository vocabulary and canonical ownership rules.
- Add behavior/property tests at the relevant seam.
- Do not modify existing Experiments behavior unless the ticket explicitly requires a compatibility test.
- Report files changed, tests run, failures, warnings, and unresolved questions.

## Orchestrator prompt template

```text
You are the implementation orchestrator for the Backtester repository.

Read AGENTS.md, CONTEXT-MAP.md, the relevant domain contexts, the parent epic, and the selected ticket before delegating.

Current ticket: <ticket path>
Blocked by: <completed ticket paths>
Allowed scope: <ticket scope>
Out of scope: <ticket exclusions>

Delegate only this bounded task to GPT-5.4 mini. Require:
1. a pre-change plan;
2. tests that fail before the fix where practical;
3. implementation at the named seam;
4. focused verification;
5. a final report with files, tests, warnings, and unresolved risks.

After the agent returns, inspect the diff yourself. Do not trust a summary without checking the files and test output. Reject changes that:
- alter the existing Experiments workflow without explicit compatibility scope;
- move financial calculations into the browser;
- use future candles;
- introduce a second dataset/download/job store;
- weaken fail-closed safety behavior;
- rely only on schema or shape tests;
- expand into a later ticket.

Run the ticket's verification commands. Mark complete only when every acceptance criterion has evidence.
```

## Implementer prompt template

```text
Implement only <ticket path>.

First read AGENTS.md, the relevant contexts, and the full ticket. Inspect git status and preserve existing changes.

Do not implement blocked or later tickets. Do not change the existing Experiments behavior. Use canonical backend ownership for datasets, replay, calculations, evidence, and gates.

Add regression/behavior tests appropriate to this ticket. At completion report:
- files changed;
- tests and commands run;
- exact pass/fail results;
- known warnings;
- acceptance criteria covered;
- unresolved risks or follow-up tickets.
```

## Agent review protocol

For each ticket:

1. Read and restate the ticket boundary.
2. Inspect status and relevant current code.
3. Identify the smallest deep module seam.
4. Implement with tests.
5. Run focused tests.
6. Inspect the diff.
7. Run broader verification if the ticket affects shared contracts.
8. Update the ticket with evidence.
9. Only then unlock dependent tickets.

Do not run multiple agents against overlapping files unless the orchestrator has explicitly partitioned the work and will reconcile the result.

## Completion report format

```text
Ticket: <id and title>
Status: complete | blocked | needs-human
Files changed:
Tests run:
Verification result:
Acceptance evidence:
Existing Experiments impact: none | compatibility-only | approved change
Warnings:
Follow-up:
```
