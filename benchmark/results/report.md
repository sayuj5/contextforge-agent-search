# Benchmark Results Log (`benchmark/results/report.md`)

Sanitized summary only. **Do not commit** passes, host tokens, resume handles, raw run payloads, credentials, or private result URLs.

## Practice Allowance Ledger

- **Total shared practice allowance**: 20 non-void runs
- **Confirmed non-void practice runs used**: 0
- **Remaining practice allowance**: 20
- **Final run used**: 0 / 1 (manual only, human operator)

## Test Tier Distinction

| Tier | Status | Notes |
| --- | --- | --- |
| C unit tests (`tests/test_inspect.py`, `tests/test_open.py`) | **20 passed, 0 failed** (2.29s) | Run with Python 3.11.9 + external contract shim (`app/models/document.py` not yet on `origin/Sayuj`) |
| C pipeline integration (`tests/test_integration.py`) | **3 passed, 2 skipped** (full suite: 23 passed, 2 skipped in 2.31s) | FastAPI app test skipped until B merges `app.main`; browser test skipped until A's crawler + Playwright Chromium |
| Real local HTTP (`uvicorn` + official `MODE=check`) | **not measured** | Blocked on B's `app.main` and `requirements.txt` |
| Browser-backed test (A's crawler + Playwright Chromium) | **not measured** | Pending A integration |
| Official hosted practice runs | **not measured** | Manual only; not started |
| Official hosted final run | **not measured** | Do not start until go/no-go checklist passes |

## Run Log

| Date (IST) | Commit | Mode | Config | Solved / Total | Median Tokens | Latency (sample size) | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| — | — | — | — | not measured | not measured | not measured | Baseline awaiting B merge (`app.main`, `app.models.document`) and official `run-benchmark.sh` |

## Failure Analysis Log

| Task / Fixture | Expected Evidence | Actual Evidence | Failure Category | Likely Cause | Owner | Fix | Regression Test | Retest Outcome |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| — | — | — | — | — | — | — | — | No failures recorded yet |
