# Ticket 180 offline capture burst

One bounded local run on Windows used the first 512 `public_market` records from
the saved production public JSONL fixture. The exact selected bytes have SHA-256
`5cf0f2f5827f0bb8c89cc34bedc503b0ff84fa3a3100d7633641651eda0c589d`.
Each concurrent writer received the same bytes. This measures local writer
behavior with a replicated single-symbol fixture, without live feeds or venue
dispatch. Each output was read through `verified_lines` and compared byte for
byte with the input.

| Writers | Records | Raw bytes | Gzip bytes | Sealed disk bytes | Seconds | Records/s | CPU seconds | Peak traced Python bytes |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 512 | 976960 | 100271 | 100889 | 0.0682 | 7508.1 | 0.0469 | 400322 |
| 2 | 1024 | 1953920 | 200542 | 201778 | 0.0841 | 12172.7 | 0.0781 | 754247 |
| 5 | 2560 | 4884800 | 501355 | 504445 | 0.2767 | 9252.2 | 0.3594 | 1845068 |

| Writers | Burst completion p50 ms | p95 ms | p99 ms |
| ---: | ---: | ---: | ---: |
| 1 | 15.940 | 31.600 | 33.611 |
| 2 | 21.626 | 40.776 | 43.480 |
| 5 | 46.872 | 91.066 | 95.306 |

Lag measures elapsed time from the coordinator entering the barrier until
each record's write returns. It includes waiting for the last writer to
be ready. Sealing and verification follow the writes. Throughput includes sealing.
CPU and traced Python allocation measurements cover the writer phase, with
tracing overhead enabled. Traced allocations exclude native memory and do not
measure process RSS. Disk figures describe sealed files, including manifests,
and do not measure peak staging or filesystem allocation. This short run does
not establish sustained throughput, live network lag, independent symbol
behavior, production capacity, or retention projections.

Run from the repository root with the worktree's `gridlab/src` on `PYTHONPATH`.
Pass the saved public JSONL path to `tools/benchmark_ticket180_capture.py`.
The script limits input to 512 records and 2 MiB and uses temporary output.
