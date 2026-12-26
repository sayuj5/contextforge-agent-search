# Benchmark Runbook (`benchmark/README.md`)

Owned by **Member C (Debojyoti)**. Keep the official `run-benchmark.sh` unmodified and never commit passes, resume handles, raw run logs, credentials, or private result URLs.

## Prerequisites (clean environment)

- Bash
- Node.js 22+
- Python 3.11+ with project dependencies installed (from Member B's `requirements.txt`)
- Port `8787` unused

## Local Smoke Check (`MODE=check`)

Only exercises the source-free `/find` -> `/inspect` -> `/open` first-slice path. A passing smoke check is the **first milestone**, not proof of full contract compliance or benchmark accuracy.

```bash
export ENGINE_CMD="python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8787" PORT=8787
MODE=check QUERY="a real query covered by the configured discovery source" bash run-benchmark.sh
```

Verify the runner prints `Engine smoke check passed.`

## Practice Runs (Manual Only — Designated Human Operator)

- **Never** run remote benchmarks automatically in CI, tests, or agent tool loops.
- **Allowance**: 20 shared non-void practice runs and **1 non-void final run**. Charge only confirmed non-void runs and log them centrally in `benchmark/results/report.md`.
- The designated human operator runs `run-benchmark.sh` locally in a private terminal following the live guide at `https://hack.produck.dev/flame/benchmark`, entering the pass locally without printing it or sharing it in chat.
- **Never** initiate `MODE=final` from automation or before the team passes the go/no-go checklist below.
- If a run is interrupted, follow the official guide's `RESUME` procedure locally using the private handle and the exact same settings. Never paste the handle into chat or repo files.

## Failure Ownership Map

| Failure Area | Owner |
| --- | --- |
| Source search protocol, access, login/cookies, timeouts, browser rendering | **A (Farhan)** |
| Route schema, caching, public search, ranking, freshness filtering | **B (Sayuj)** |
| Segmentation, table structure, chart fallback, evidence loss, warnings, ID stability | **C (Debojyoti)** |

Investigate cross-module failures jointly, change one major variable per batch, and add a regression test before re-running.

## Go / No-Go Checklist Before Single `MODE=final` Attempt

- [ ] Actual integrated engine starts cleanly on `127.0.0.1:8787` with zero hardcoded brands/answers
- [ ] Official unmodified `MODE=check` passes against real source-free query
- [ ] `python3 -m pytest -q` passes (with any optional skips accurately justified)
- [ ] Zero unresolved critical/blocking failures from latest practice batch
- [ ] Time remaining before deadline verified against organizer announcements
- [ ] Team account, pairing, and remaining run allowance confirmed
- [ ] Clean repository state (no secrets, credentials, raw runs, or stray artifacts)
- [ ] Demo video (≤ 3 min) recorded and separate project hand-in ready
