# Original-code characterization

Characterization captures observable behavior from a single original source file without a user-written test suite. Source and argument data are sent only to the sandbox for execution. An optional Groq request receives function metadata and may propose additional JSON arguments.

```mermaid
flowchart LR
    S[Original source] --> A[Tree-sitter AST discovery]
    A --> G[Seeded JSON input generation]
    G --> R[Isolated original execution]
    R --> O[Structured observed behavior]
    O --> C{Repeated observations agree}
    C -->|Yes and supported| D[Characterization dataset with expectations]
    C -->|Different, incomplete, or unsupported| E[Dataset with explicit case status]
```

## Run a demonstration

Start the API using the instructions in the root README. Open PowerShell in the repository root and start Docker Desktop using Linux containers. Ensure Docker supports memory, swap, CPU, and PID limits. Pull the Node 20 image if it is missing.

```powershell
docker pull node:20-slim
$result = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/characterize -ContentType 'application/json' -InFile .\examples\characterize-es5.json
$result | Select-Object status, generated_cases, captured_cases, coverage, dataset_id
$result.cases | ConvertTo-Json -Depth 20
```

This example discovers `passes(score)`, proposes inputs around 50, and captures the function's observed results twice per case. It needs no Groq key and supplies no tests. View the complete saved JSON in `backend/data/characterizations/<dataset_id>.json`. If Docker cannot provide the approved runtime and controls, the response contains explicit errors and no expectations for those cases.

The Python request in `examples/characterize-division.json` probes original Python 2 division. In the root `.env`, set `CHARACTERIZATION_ENABLE_PYTHON2=1`, ensure the approved image is present, restart the API, then submit the request.

```powershell
docker pull python:2.7.18-slim
$result = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/characterize -ContentType 'application/json' -InFile .\examples\characterize-division.json
$result.cases | ConvertTo-Json -Depth 20
```

Inspect the positive and negative integer, floating-point, and zero-divisor cases in the resulting JSON. The sandbox determines the actual expectations. The example response in `examples/characterize-runtime-unavailable.json` was captured against a host whose Docker resource controls were unavailable.

## API and dataset

- `POST /characterize` accepts `code` and `language` plus optional settings. Defaults are 8 functions, 8 cases per function, 12 total cases, 2,048 bytes per argument list, a 60-second deadline, two observations per case, and seed 42. Hard caps and additional options are shown under `/docs`. Optional `source_sha256` returns HTTP 409 when it differs from the submitted source.
- An optional `characterization` object on `POST /migrate` takes the same limit settings. The dataset is attached to the response independently of migration and sandbox verification, including for code with no modernization findings. A capture failure leaves the existing migration flow and supplied tests available.
- A response is `completed` when the discovered, supported functions have captured observations for every planned case and discovery was complete. `partial` includes excluded functions, missing observations, or nondeterministic output. `unsupported` covers sources outside the supported subset or the disabled Python 2 runtime. `error` covers invalid source or an execution failure that prevents any capture. A rejected request returns its HTTP validation error separately.
- Each case records its arguments, seed, input strategy, runtime, source hash, stable ID, case status, executions, duration, and exit status when available. Only `captured` cases carry `expected`. The source hash covers the exact UTF-8 text, including line endings. Use `Dataset.validate_source` when loading an existing dataset. Keep the same source, settings, application version, and runtime image for repeatable inputs. Dataset IDs and execution timing can vary.
- JSON is saved locally using atomic replacement under `backend/data/characterizations/`. Set `CHARACTERIZATION_DATA_DIR` to choose another local directory. Metrics store counters and durations in the existing SQLite database, while the JSON dataset contains the actual observations. Coverage is explicitly `unavailable`.
- Optional `llm_assisted: true` sends metadata for one ambiguous supported function to Groq. Suggestions go through arity, JSON type, size, and depth validation. Characteristics of future inputs may vary when the model is enabled. Model responses contain only arguments and never supply the expected values.

## Supported behavior and limits

Discovery looks for synchronous top-level Python function definitions, JavaScript function declarations, and top-level ES5 `var` bindings initialized with function expressions. It tracks simple positional parameters, scalar defaults, and nearby literals and comparisons. The scope scan supports simple closures and flags unresolved references and module-level side effects. Python standard-library `math`, `random`, and `time` imports and future directives are recognized. Browser jQuery and DOM calls, explicit I/O or external dependencies, dynamic module initialization, classes and instance state, generators, async functions, and ambiguous signatures require manual handling. Static discovery is conservative and can miss dynamic behavior or reject programs it cannot resolve.

Each observation runs in a fresh Docker container. Tagged JSON distinguishes Python integers and floats, booleans, bytes and Unicode, Python lists and tuples, JavaScript null, undefined and sparse array holes, and successful returns versus exceptions. JavaScript numbers share a single numeric type. Python 2 receives JSON strings as Unicode. Mapping keys are normalized for comparison. Console output captures ordinary stdout and has a size limit. Unsupported objects, oversize results, and output beyond the limit produce explicit unsupported cases. Exceptions follow the original runtime's category and message. Only the last exit status is shown for a repeated case.

Repeated discrepancies in outputs, exception details, or stdout are reported as nondeterministic. Detected uses of time or randomness are excluded from stable expectations even when limited samples happen to match. Stable samples offer evidence for those inputs. The deadline bounds scheduling and capture, while Docker's cleanup can take additional time.

## Sandbox and security

Python 2.7 is end-of-life and may contain known vulnerabilities. Legacy execution is disabled by default and must be enabled locally. Run trusted legacy projects on a local machine with an updated Docker engine. Both harnesses use the Phase 5 confinement controls, host timeouts, resource preflight, and cleanup. API callers cannot choose an image or command. The local operator may configure approved images through `SANDBOX_PYTHON2_IMAGE` and `SANDBOX_NODE_IMAGE`. Use digests where immutable runtime identity matters.

Node's VM context helps isolate function globals and capture console output. The Docker container provides the actual isolation boundary. Submitted programs can still attempt to manipulate their own harness or observations. Treat captured output as untrusted. Actual branch coverage, differential comparison against the migrated candidate, and counterexample-driven repair are reserved for later work.
