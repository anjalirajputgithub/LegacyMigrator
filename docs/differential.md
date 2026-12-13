# Differential verification

Phase 7 checks a migrated single-file candidate against the original observations captured in Phase 6. A comparison proves agreement only for the cases and observable channels it checks.

## Data flow

```mermaid
flowchart LR
    A[Original source or SHA-256] --> B[Validate Phase 6 reference]
    C[Saved or submitted dataset] --> B
    B --> D[Exclude unavailable or unstable cases]
    D --> E[Fix visible and held-out sets]
    E --> F[Execute candidate twice per case in Docker]
    F --> G[Compare tagged observations]
    G --> H[Per-case evidence and aggregate status]
```

A migration session generates original observations once or reuses a saved local dataset. It takes a deep snapshot, fixes the comparison policy and holdout, and reruns the supported candidate cases from scratch on each applicable attempt. Original code, supplied tests, dataset, and policy stay outside model control. Independent container runs cost more than a shared interpreter but avoid cross-case mutable state. Scheduling stops at the shared deadline. Docker cleanup can take additional time.

```mermaid
flowchart TD
    A[Analyze original and optionally characterize] --> R[Retrieve repository context]
    R --> P[Propose candidate]
    P --> V[Check target syntax and legacy rules]
    V -->|Pass| C[Review]
    C -->|Approve| U[Run unchanged user tests when supplied]
    U -->|Pass or absent| D[Differential verification if enabled]
    D -->|Match or disabled| F[Finalize candidate]
    V -->|Repairable| S[Check shared attempt and model budgets]
    C -->|Revise| S
    U -->|Code failure| S
    D -->|Visible regression with usable counterexample| S
    D -->|Partial, infrastructure failure, or holdout regression| F
    S -->|Budget remaining| X[Repair candidate]
    S -->|Budget exhausted| F
    X --> V
```

```mermaid
flowchart LR
    M[Visible mismatches] --> D[Select representative counterexamples]
    D --> B[Fit exact evidence into prompt budget]
    B --> L[Repair with code, critique and diagnostics]
    L --> V[Revalidate and replay supported inputs]
    V -->|Confirmed visible regression and budget remains| M
    V -->|Held-out regression| H[Stop and report]
    V -->|Match| P[Report agreement on compared cases]
```

## API

`POST /verify/differential` accepts `language`, `migrated_code`, and `original_code` or its exact `source_sha256`. Provide `characterization_id` for a saved Phase 6 dataset, `dataset` for an external JSON reference, or original code plus optional `characterization` options to capture on demand. External references are labelled `external_dataset`; they can be compared standalone but are excluded from the automatic migration path. A stale source hash returns 409, a missing local ID returns 404, and malformed metadata returns 422. An unavailable runtime is represented as a result, with no fabricated comparisons.

```json
{
  "language": "python",
  "original_code": "def divide(a,b):\n    return a/b\n",
  "migrated_code": "def divide(a,b):\n    return a//b if isinstance(a,int) and isinstance(b,int) else a/b\n",
  "characterization": {"max_total_cases": 3},
  "comparison_policy": {"strict_types": true, "compare_stdout": true}
}
```

`POST /migrate` accepts an optional `differential_verification` object with the same settings plus repair controls. For example:

```json
{
  "language": "javascript",
  "code": "function coerces(value) { var one = 1; return value == one; }",
  "characterization": {"max_cases_per_function": 3, "max_total_cases": 3},
  "differential_verification": {
    "max_attempts": 2,
    "max_llm_calls": 4,
    "max_cases": 3,
    "max_sandbox_s": 120,
    "auto_repair": true
  }
}
```

The migration response keeps the original static and unit-test fields and adds `differential`, `repair_history`, and `evidence`. Differential verification requires a complete comparison to report success. An independent holdout may be unavailable for a small suite. When the comparison itself is required and unfinished, the top-level `verified` remains false even if user tests passed. Capture and execution stay opt-in for callers that omit the new field.

`max_attempts` defaults to the existing migration setting. `max_llm_calls` defaults to 20 and includes optional model-assisted original input suggestions used in the same migration. The session defaults to 12 replay cases, 90 seconds of elapsed budget, four representative counterexamples, and 8,192 repair-feedback bytes. The feedback cap applies to diagnostics and exact examples. The original and previous candidate source use their existing source-length bounds. A valid comparison may still surface evidence too large to include in repair.

## What counts as agreement

| Channel | Policy |
| --- | --- |
| Return types | Strict by default. Python 2 `long` and Python 3 `int` use the same integer tag. Python 2 bytes and Python 3 text remain distinct. JavaScript has one number tag. |
| Numeric values | Absolute and relative tolerances default to zero. They apply to float and Node number comparisons. Set `strict_types: false` for numeric cross-tag comparison. Integer-to-integer remains exact. NaN agrees with NaN, infinity must agree in sign, and signed zero remains distinct. |
| Collections | Arrays, lists and tuples compare recursively in order. Mapping keys and sets use exact typed identities with normalized ordering; sets do not use numeric tolerance. Sparse entries, undefined and null remain separate. |
| Exceptions | Return and raise outcomes differ. Categories match by exact runtime class name. Exception messages compare by default and can be disabled explicitly. There is no blanket mapping between unrelated exception classes. |
| Output and exit | Captured stdout compares as bytes by default. A repeatable missing function or an explicit Python exit differs from a normal observation. Unsupported serialization or a generic process failure leaves an explicit error or exclusion. |

External I/O and side effects beyond captured stdout are outside the harness. The reference and candidate may have unsupported functions, including browser jQuery, dynamic or external state, async functions, stateful receiver bindings, and non-serializable return types. The Docker restrictions apply to both sides. Python 2.7 remains end-of-life and explicit opt-in. The harness is not tamper-proof against intentionally malicious source. Counterexample output is untrusted and may be sent to Groq during repair.

A valid mismatch wins over unrelated matches or infrastructure errors. With no valid comparison there is no equivalent result; a runtime failure with zero comparisons yields `error`. All eligible comparisons need to finish, the reference needs to be complete, and every comparison needs to match for `equivalent_on_tested_inputs`. Other incomplete sessions report `partial`, `unsupported`, `error`, or `skipped`. Match rate is matched divided by matched plus mismatched. Verified case fraction is valid comparisons divided by eligible original cases. Both are null with an empty denominator. Statement and branch coverage remain unavailable.

The holdout is fixed by seed among eligible, selected deterministic inputs, with roughly one held-out case per four non-LLM cases in each sufficiently sampled function. The split preserves generation categories in the visible set where practical. Neither held-out inputs nor their observations are included as repair feedback. A held-out failure ends automatic repair and appears in the evidence. Small suites expose `holdout.status: unavailable`.

## Metrics

SQLite retains existing migration and characterization records. `GET /metrics` adds separate `differential.standalone` and `differential.migration` summaries. Each verification request or opt-in migration is one session.

- Generated cases count new original inputs from that session; reused cases are counted as eligible when applicable. Matched, mismatched, held-out planned and matched, unsupported and skipped counts describe the returned candidate. Holdout failures count sessions with a failure on any attempted candidate.
- Verification attempts, infrastructure failures and verification duration count candidate replays across the session. Session regression rate divides sessions with any confirmed regression by sessions with at least one valid comparison. Match rate pools valid comparisons for returned candidates.
- First-attempt pass rate uses sessions where the first candidate reached differential verification. A standalone request has one candidate. An incomplete replay counts as a non-pass.
- A session with an attempted differential-triggered repair succeeds only if migration completes with a full comparison. Repair success rate divides successful sessions by all sessions with at least one such repair attempt. Mean repairs uses all sessions in the selected group.
- Reported averages cover observed verification wall time and, for migrations, total elapsed time. LLM request counts include optional input generation performed within the session.

## Run both demos

Start Docker Desktop in Linux-container mode with memory, swap, CPU and PID limits available. Configure `CHARACTERIZATION_ENABLE_PYTHON2=1` in the root `.env` for the Python demo. Phase 7 uses the Phase 5 Python 3 and Node 20 images for candidates. Pull missing images and start Uvicorn from `backend/`.

```powershell
docker pull python:2.7.18-slim
docker pull python:3.12-slim
docker pull node:20-slim
Set-Location backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

From the repository root in a second terminal:

```powershell
.\.venv\Scripts\python.exe .\examples\run_differential_demo.py python
.\.venv\Scripts\python.exe .\examples\run_differential_demo.py javascript
```

The script captures original behavior without user unit tests, reuses that dataset for an incorrect candidate, prints actual counterexamples, and checks a supplied corrected candidate. It makes no Groq calls. The Docker-marked `test_real_repair_with_controlled_llm` demonstrates the full repair loop for both languages using controlled model responses and real runtimes. Three cases make the demo independent of held-out selection. A live `/migrate` request requires a Groq key and may return a different candidate or a manual-review decision.

From `backend/`:

```powershell
..\.venv\Scripts\python.exe -m pytest -q -m "not docker"
$env:CHARACTERIZATION_ENABLE_PYTHON2 = '1'
..\.venv\Scripts\python.exe -m pytest -q -m docker -rs
..\.venv\Scripts\python.exe -m pytest -q -m docker -rs tests/test_differential_docker.py -k real_repair
```

The test fixture manifest in `backend/tests/samples/differential/cases.json` identifies every original, incorrect and corrected program, probe input and expected classification. Real tests obtain the expected values by running the original fixture in Docker. See the clearly labeled mocked JSON examples under `examples/` for counterexample and evidence field shapes.

## Live repair evidence

The [README](../README.md#live-groq-repair-demonstration) shows how to run the migration service with live Groq in autonomous and controlled-initial modes. Both modes use the same verification gates. The controlled seed skips reviewer approval to expose its actual behavioral evidence. The resulting repair uses Groq and must pass reviewer approval and replay. An initial seed that happens to match cannot receive a successful migration verdict based on the seed alone.

Python 3 lazy `range` and iterator results can be identified without enumerating them. Candidate traces record their type only, so returning one in place of an original list is a confirmed type regression. These tags are excluded from reference expectations. The original oracle remains unchanged.

The per-attempt developer trace records a detached copy of the observed candidate and report. Holdout observations can appear in the operator's final JSON. Only visible counterexamples are serialized to the repair prompt. Each attempt checks the remaining session deadline before starting model or sandbox work. Provider requests receive a timeout capped by that remaining budget.
