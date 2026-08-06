# Dependency and parallelization map

## Dependency graph

```text
00 Epic contract
   |
   +--> 10 Dataset selection/readiness --------+
   |                                           |
   +--> 11 Typed configuration ----------------+--> 12 Studio shell/configuration UI
   |                                           |
   +--> 13 Indicator snapshot/classifier --> 14 Gates/actions --> 15 Guarded transition
   |                                                                  |
   +---------------------------------------------------------------> 16 Evidence contract
                                                                                 |
                                                                         17 Analysis UI

18 Tests run continuously and are required by every implementation ticket.
19 Documentation starts with 00 and is completed after 16/17/18.
```

## Parallel work

After `00`:

- `10`, `11`, and the documentation skeleton in `19` may proceed in parallel.
- `13` may begin after the indicator/configuration shapes in `11` are agreed.
- `12` may build the new route and dataset selector after `10` and the typed request shape in `11`; it does not need execution to start.

After `11`:

- `13` and the non-executing portions of `12` may proceed in parallel.
- `18` can add configuration and no-lookahead tests in parallel with implementation.

After `13`:

- `14` can proceed.
- `12` can wire classifier fields and preview placeholders, provided it does not invent result data.

After `14`:

- `15` can proceed.
- `16` can prepare schemas and evidence DTOs, but cannot claim execution evidence until `15` supplies it.

After `10`, `11`, and `16`:

- `12` can complete dataset selection, submission, and result rendering.
- `17` can build the analysis view against typed backend evidence.

## Blocking rules

- `12` is blocked from claiming an executable workflow until `10`, `11`, and `16` are available.
- `15` is blocked until `13` and `14` are complete.
- `16` is blocked from reporting transition evidence until `15` is integrated.
- `17` is blocked from rendering authoritative metrics until `16` is complete.
- `19` cannot declare rollout readiness until `18` passes.

## Merge order

1. Contract and dataset foundations.
2. Engine classifier and transition safety.
3. Evidence contract.
4. Studio wiring and analysis.
5. Full verification and documentation closure.
