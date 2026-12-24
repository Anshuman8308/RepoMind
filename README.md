# RepoMind

RepoMind is a maintained derivative of PatchPilot, originally authored by Hardik (MIT). See [NOTICE.md](NOTICE.md) for provenance and changes. The existing screenshots illustrate the inherited dashboard.

[![CI](https://github.com/hrdk6/RepoMind/actions/workflows/ci.yml/badge.svg)](https://github.com/hrdk6/RepoMind/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Dashboard: React + TypeScript](https://img.shields.io/badge/dashboard-React%20%2B%20TypeScript-3178C6?logo=typescript&logoColor=white)](apps/web)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)](LICENSE)

**An autonomous repository-level bug-fix agent, and the evaluation platform that
tells you whether it actually works.**

**Built with** Python · FastAPI · LangGraph · SQLAlchemy + Alembic · React +
TypeScript + Vite · Docker · Qdrant · GitHub Actions

Give RepoMind a repository and an issue. It indexes the code structurally,
retrieves the relevant symbols *with their import and call-graph neighbours*,
asks a configurable model for a plan and then a patch, runs that patch inside a
locked-down sandbox, and feeds the failures back into a bounded repair loop.
Every decision, diff, command and number is persisted and inspectable.

It also benchmarks models against each other on identical tasks, and reports the
result honestly — with confidence intervals, sample-size warnings, and a note
saying which numbers are estimates.

```
INGEST ─▶ INDEX ─▶ RETRIEVE ─▶ PLAN ─▶ GENERATE_PATCH ─▶ VALIDATE_PATCH
                       ▲                                        │
                       │                                        ▼
                       └─ REPAIR_OR_FINISH ◀─ ANALYZE_RESULT ◀─ SANDBOX_TEST
                                  │
                                  ▼
                              FINISHED
```

![A run that fixed the bug, shown as a change under review: the issue as its subject, a Verified +1 verdict, the nine stages as a route with the time spent in each, change info, and the review log of every transition with its reason](docs/images/run-detail.png)

---

## Why this exists

Most "AI fixes your bugs" demos are a prompt and a diff viewer. The hard parts
are elsewhere:

| The hard part | What RepoMind does about it |
| --- | --- |
| Finding the right code in a repository too large for a context window | Symbol-aligned chunking plus hybrid retrieval — semantic, lexical, import-graph, call-graph, failure-trace — where **every chunk carries the reason and weight that selected it** |
| Running code a model just wrote | Copy-not-mount workspaces, `--network none`, non-root, dropped capabilities, CPU/memory/PID/time/output limits, and a patch policy that refuses CI configs, lockfiles and path traversal |
| Knowing when to stop | A deterministic, rule-based `ANALYZE_RESULT`, a retry budget enforced in exactly one place, and early stops for unsafe or repeated patches |
| Knowing whether it works | A benchmark harness that runs identical tasks across models and reports pass rate, adjusted pass rate, latency percentiles, tokens, estimated cost and retries — with Wilson intervals and explicit caveats |

**What it does not do:** repair arbitrary software unattended. Every patch is an
artifact you review. RepoMind never merges, pushes or opens a pull request.

---

## Run the demo (no API key, no network, ~1 minute)

The new CLI command is `repomind`; `patchpilot` remains available for compatibility with existing scripts. Internal Python import paths and environment variables retain their original names.

**macOS / Linux**

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
repomind demo
```

**Windows (PowerShell)** — run each line separately; Windows PowerShell 5.1 does
not accept `&&` as a statement separator:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\repomind.exe demo
```

Calling the executables inside `.venv\Scripts\` directly avoids activation
entirely, which also sidesteps PowerShell's script-execution policy blocking
`Activate.ps1`.

That ingests three bundled fixture repositories, indexes them, retrieves
context, generates patches, runs them in a sandbox and verifies the result.
Real output, from a machine with no usable Docker daemon (log lines trimmed):

```
sandbox: local (isolated=False)
  NOTE: no isolation available here; fixtures only.
queued calc-service-zero-division -> run_01m3887bae9ntmcb
queued text-pipeline-punctuation -> run_01m3887baqf9693r
queued task-queue-pagination -> run_01m3887bat1vrj26

waiting for the worker...

[PASS] calc-service-zero-division   fixed              attempts=1 sandbox=local run=run_01m3887bae9ntmcb
[PASS] text-pipeline-punctuation    fixed              attempts=1 sandbox=local run=run_01m3887baqf9693r
[PASS] task-queue-pagination        fixed              attempts=1 sandbox=local run=run_01m3887bat1vrj26
```

With a Docker daemon running, the first two lines instead read
`sandbox: docker (isolated=True)` and every command runs inside a container.

> The default model is `mock:deterministic` — a **test double** that replays a
> scripted patch, not a model doing reasoning. It exists so the entire pipeline
> is exercisable offline and in CI. Swap in a real model with `--model` once you
> have a key. The benchmark report labels mock models as test doubles everywhere
> they appear.
>
> For an offline run against a repository *without* a scripted solution, use
> `mock:heuristic`: a rule-based repair baseline that reads no answer key. It
> localises the defect from the failing test output and tries classic bug-fix
> operators (zero-division guards, 1-indexed offsets, `dict.get`, docstring
> contracts, boundary tweaks), one ranked candidate per repair attempt. It fixes
> all three fixture tasks and simple bugs of the same shapes elsewhere, and ends
> without a fix, instead of guessing, when no operator applies.

### The whole stack

```bash
docker compose -f infra/docker-compose.yml up --build
```

Dashboard at <http://localhost:5173>, API docs at <http://localhost:8000/docs>.
Every port is published on `127.0.0.1` only.

### In production

```bash
export PATCHPILOT_API_KEYS=$(openssl rand -hex 32)
export POSTGRES_PASSWORD=$(openssl rand -hex 24)
docker compose -f infra/docker-compose.yml -f infra/docker-compose.prod.yml up -d --build
```

The production override runs PostgreSQL with a one-shot migration step, puts
the worker in its own container (the only one holding the Docker socket), runs
the API unprivileged behind the dashboard's proxy, requires an API key on every
request, and deletes finished runs after 30 days. With
`PATCHPILOT_ENVIRONMENT=production` the API also refuses to start without keys,
refuses the unisolated sandbox, and refuses run requests that would loosen the
sandbox policy or read a directory on the host. Terminate TLS in front of it.

### Without Docker Compose

Two terminals:

```bash
patchpilot serve                            # API + background worker on :8000
```

```bash
cd apps/web && npm install && npm run dev   # dashboard on :5173
```

On Windows PowerShell, use `.\.venv\Scripts\patchpilot.exe serve` and run the
`cd` and `npm` steps as separate lines.

---

## What a run looks like

**1. Create a run.** Repository URL or local path, the issue text (or a GitHub
issue number), a model, and the retry budget. If the sandbox is not isolated on
your machine, the form says so before you start rather than after.

**2. Watch the state machine.** Each transition is recorded with a reason and a
duration, streamed as it happens:

```
               · -> INGEST             985ms  pinned sha256:d8de3dcf8251c925;
                                              sandbox=local (NOT isolated);
                                              baseline reproduced the failure
          INGEST -> INDEX                8ms  indexed 6 files into 22 symbol chunks
                                              (6/12 imports resolved)
           INDEX -> RETRIEVE             2ms  selected 12 chunks across 3 files (1918 chars)
        RETRIEVE -> PLAN                 5ms  root cause: paginate() documents 1-indexed
                                              pages but computes `start = page * per_page`…
  GENERATE_PATCH -> VALIDATE_PATCH       0ms  accepted: 1 file(s), +1/-1
  VALIDATE_PATCH -> SANDBOX_TEST      1847ms  local: validation passed
    SANDBOX_TEST -> ANALYZE_RESULT       3ms  The validation command passed inside the sandbox.
  ANALYZE_RESULT -> REPAIR_OR_FINISH     0ms  no further attempt is justified
REPAIR_OR_FINISH -> FINISHED             0ms  final status fixed (validation-passed)
```

**3. Inspect the retrieval trace.** Not "here is some context" — here is the
score and every reason that produced it:

| # | Symbol | Score | Why it was included |
| --- | --- | --- | --- |
| 1 | `tests/test_pagination.py::test_store_lists_first_page` | 2.749 | `semantic-similarity +0.99` `lexical-overlap +0.31` `named-in-failure-output +0.90` `test-referencing-symbol +0.55` |
| 6 | `task_queue/api.py::TaskStore.list_tasks` | 2.058 | `semantic-similarity +0.68` `lexical-overlap +0.22` `named-in-failure-output +0.54` `import-graph-neighbor +0.35` `call-graph-neighbor +0.27` |
| 9 | `task_queue/pagination.py::Page` | 1.629 | `semantic-similarity +0.63` `lexical-overlap +0.11` `named-in-failure-output +0.54` `import-graph-neighbor +0.35` |

The failing tests rank highest here because the baseline output names them —
which is correct, but it means the suspect function itself sits mid-table. The
graph signals are what pull `task_queue/pagination.py` in at all: the issue text
never names it.

The same trace in the dashboard, for the `text_pipeline` fixture, where the bug
sits one import hop away from the module the failing tests exercise:

![The retrieval trace: every chunk put in front of the model, with its score and each signal that contributed to it](docs/images/retrieval-trace.png)

**4. Read the evidence.** Baseline output from before the patch, the model's
structured plan, the diff, the exact commands run in the sandbox with their exit
codes and resource limits, and the token/cost/latency breakdown. Then review the
patch yourself.

### The dashboard

Three pages, all reading real persisted data:

- **New run** — repository, issue, model, budget, sandbox controls. Models you
  have not configured are listed but disabled, with the env var that would
  enable them.
- **Run detail** — each run reads like a change in a code-review tool: the issue
  as its subject, a Verified +1/−1 verdict dial, and the nine stages drawn as a
  flight path: a magenta route through each stage reached, the time spent in
  each, and a red waypoint where a failed run stopped. Below it sit a live review log, the
  proposed diff with line-number gutters, one patchset per attempt with its plan
  and sandbox checks, and the retrieval trace. Pick a signal in the trace's
  legend to highlight every chunk it selected.
- **Benchmarks** — model comparison table with 95% confidence intervals, charts
  for pass rate / latency / cost / retries, filters by tag and outcome, and
  JSON + Markdown export.

![A benchmark of two models on identical tasks: pass rate with a 95% confidence interval, latency percentiles, retries, tokens and estimated cost, with a small-sample warning](docs/images/benchmark.png)

The dashboard's look is "follow the magenta line": on an aeronautical chart the
planned route is drawn in magenta, and a run is drawn as a flight along the
agent's state machine. It uses Instrument Serif and Sans with JetBrains Mono for
machine output, all self-hosted. Each page has one entrance animation (the route
drawing itself, the queue landing, chart bars growing), and all motion turns off
under `prefers-reduced-motion`. It follows the system light/dark preference and
reflows down to phone width. Its visual system (tokens, colour rules, motion,
components) is documented in [`DESIGN.md`](DESIGN.md).

---

## Finding bugs without an issue

Paste a repository link, choose **Find bugs** on the New run page (or run
`patchpilot hunt <url>`), and leave the issue empty. A hunt has two halves, and
only the second is trusted:

1. **Discovery.** Python files are ranked by how likely they are to hide a bug
   (control-flow density, size, no test touching them, recent churn). The model
   reviews the top ones with line numbers and lists concrete defects with
   evidence. Claims about files, lines or functions that do not exist are dropped.
2. **Verification.** The findings for each file become one ordinary repair run
   that must add `tests/test_patchpilot_regression.py`. The run counts as fixed
   only if those tests **fail on the original code and pass with the fix**, and
   the rest of the suite still passes. A "bug" the model imagined cannot meet
   that bar, so it ends unverified instead of shipping a plausible non-fix.

```bash
patchpilot hunt https://github.com/owner/repo --model groq:openai/gpt-oss-120b --max-findings 3
```

The same fail-before/pass-after rule applies to ordinary runs whenever the
baseline does not fail: a repository with no tests, or whose tests already pass,
cannot otherwise tell a fix from no fix.

Practical limits: Python only; the regression tests are the model's own, so
review them with the patch; and on Groq's free tier a hunt is bounded by each
model's daily token quota (a hunt stops early, with a clear message, when it
runs out). Set `PATCHPILOT_SANDBOX_SETUP_NETWORK=true` so repositories can
install their declared dependencies: setup gets the network, and the container
is disconnected (and checked) before any test or generated code runs.

## Benchmarking

```bash
# The harness against itself, offline.
patchpilot bench patchpilot-fixtures -m mock:deterministic -m mock:stubborn

# A hosted model against a local one, on identical tasks.
export PATCHPILOT_OPENAI_API_KEY=sk-...
patchpilot bench patchpilot-fixtures -m openai:gpt-4o-mini -m ollama:qwen2.5-coder
```

Real output from `mock:deterministic` (replays the reference fix) versus
`mock:stubborn` (patches that apply but never fix), with `openai:gpt-4o`
requested but not configured (the Markdown report, some columns omitted):

```
## Skipped models
- `openai:gpt-4o`: no OpenAI API key configured

| Model | Pass rate | 95% CI | Adjusted | Patch applied | Median | Retries/task | Tokens | Est. cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `mock:deterministic *(test double)*` | 100% (3/3) | 44% to 100% | 100% (3 confirmed) | 100% | 2.8s | 0.00 | 17,685 | $0.00 |
| `mock:stubborn *(test double)*`      |   0% (0/3) |  0% to 56%  |   0% (3 confirmed) | 100% | 7.0s | 2.00 | 61,028 | $0.00 |

## How to read this
- **Small sample.** 2 model(s) were evaluated on 3 task(s), below the 10-task
  threshold at which these rates start to mean much. Read the confidence
  interval, not the point estimate: a 3-for-3 result is consistent with a true
  pass rate near 40%.
- **Test doubles included.** Models prefixed `mock:` replay a scripted patch…
```

Three tasks is not a benchmark of model capability, and the report says so.
`docs/evaluation.md` defines every metric and what it does and does not prove.

---

## Architecture

```
apps/web        React + TypeScript + Vite dashboard
apps/api        FastAPI, SQLAlchemy, Alembic, database-backed worker, CLI
packages/core   domain models, Protocol interfaces, config, logging, diff engine
packages/indexer  scanner, Python AST parser, dependency graph, embeddings,
                  vector store, hybrid retrieval
packages/agent    ingest, prompts, structured output, patch policy,
                  LangGraph state machine, model adapters
packages/sandbox  disposable workspaces, hardened Docker sandbox, local fallback
packages/evals    datasets, benchmark runner, metrics, reports
fixtures          three broken Python repositories + datasets + scripted solutions
```

`packages/core` defines the models and the `Protocol` interfaces. Every other
package depends on core and on nothing else inside RepoMind — the agent
depends on the *shape* of a sandbox, not on `patchpilot_sandbox`. That is what
makes the extension points real:

| To add | Implement | Register |
| --- | --- | --- |
| TypeScript support | `CodeParser` | `register_parser(TypeScriptParser())` |
| A remote sandbox (E2B, Firecracker) | `Sandbox` (2 methods) | `PATCHPILOT_SANDBOX_BACKEND=e2b` |
| Another model provider | `LLMAdapter` | a branch in `build_adapter` |
| A different vector store | `VectorStore` | `build_vector_store` |

Full detail in [`docs/architecture.md`](docs/architecture.md).

### Notable implementation choices

- **Symbol-aligned chunks, not token windows.** The unit of retrieval is a
  function, method, class header or module preamble with decorators, signature
  and docstring intact — something a model can actually patch.
- **A pure-Python diff applier.** RepoMind does not shell out to `git apply`.
  Doing so would run a binary over attacker-influenced input on the host
  *before* the sandbox exists. Application is all-or-nothing.
- **`ANALYZE_RESULT` is rule-based.** Whether to spend another attempt is a
  budget decision. Making it a model call would make runs unreproducible and let
  a model talk itself into an unbounded loop.
- **The mock adapters are honest test doubles.** They replay scripted edits from
  `fixtures/solutions/` — which live *outside* the fixture repositories, so
  nothing inside a repo under test tells a model where the bug is. The one
  exception, `mock:heuristic`, never opens those files; it is a rule-based
  baseline that must find the fix from the failing output alone.

---

## Security

RepoMind downloads code it did not write, asks a model to modify it, and
executes the result. [`docs/security.md`](docs/security.md) states the threat
model, the controls and the limits without hedging. The short version:

- The repository is **copied** into the sandbox, never bind-mounted. No host
  path is visible to the container. Each attempt gets a fresh workspace.
- `--network none`, non-root user, `--cap-drop ALL`, `no-new-privileges`, and
  memory / swap / CPU / PID / tmpfs / wall-clock limits.
- A patch policy that refuses CI configs, lockfiles, Docker files, dotfiles,
  secrets, path traversal and oversized diffs — and **ends the run immediately**
  on a violation rather than spending a retry.
- Sandbox output is ANSI-stripped, path-masked, secret-redacted and truncated
  before it is stored, logged or put back in a prompt.

- API keys (`PATCHPILOT_API_KEYS`) guard every `/api/v1` route, and production
  refuses to start without them. The server, not the request, decides a run's
  sandbox limits, network access and image.
- Repository checkouts are immutable and symlink-free, so a link to a file on
  the host can never be indexed, sent to a model or copied into a sandbox.

**Honest limits:** Docker is kernel-shared isolation; a container escape defeats
all of it. Disk is not bounded on storage drivers without `--storage-opt`. API
keys are shared secrets, not per-user identities. Redaction is pattern matching,
not a guarantee. `docs/security.md` lists all of them and the hardening roadmap.

### The local sandbox

When Docker is unavailable, RepoMind can fall back to running commands as your
user with **no isolation at all**. This exists so CI and contributors can
exercise the pipeline against the trusted fixture repositories. It is refused in
production, can be disabled outright, and every run, every UI page and every
benchmark report records whether the sandbox was actually isolated.

---

## Configuration

Everything is environment-driven with working defaults — copy
[`.env.example`](.env.example) and edit, or run with nothing set at all. **No
cloud account, API key or proprietary service is required.**

| Variable | Default | Notes |
| --- | --- | --- |
| `PATCHPILOT_ROUTER_BASE_URL` | `http://127.0.0.1:31415/v1` | A model router (one endpoint, many models), used as `router:auto` |
| `PATCHPILOT_ROUTER_API_KEY` | unset | Enables the `router:*` models; the router switches models when a quota runs out |
| `PATCHPILOT_GROQ_API_KEY` | unset | Enables the `groq:*` models in the dropdown (key from console.groq.com/keys) |
| `PATCHPILOT_GROQ_MODELS` | `openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b` | Groq models listed first; with a key the dropdown follows Groq's live model list |
| `PATCHPILOT_DEFAULT_MODEL` | `mock:deterministic` | `provider:model`; `openai:`, `anthropic:`, `groq:`, `ollama:`, `openai-compat:` |
| `PATCHPILOT_EMBEDDING_PROVIDER` | `hash` | Local, deterministic, free. `openai` for any OpenAI-compatible endpoint |
| `PATCHPILOT_QDRANT_URL` | unset | Unset uses the on-disk local vector store |
| `PATCHPILOT_DATABASE_URL` | SQLite | PostgreSQL-compatible; no dialect-specific types |
| `PATCHPILOT_SANDBOX_BACKEND` | `auto` | `auto` prefers Docker; `local` has no isolation |
| `PATCHPILOT_MAX_REPAIR_ATTEMPTS` | `3` | Default and hard cap on the repair loop |
| `PATCHPILOT_GITHUB_TOKEN` | unset | Optional; pasting issue text always works |
| `PATCHPILOT_CORS_ORIGINS` | `http://localhost:5173` | Dashboard origins; comma-separated or a JSON list |
| `PATCHPILOT_ENVIRONMENT` | `local` | `production` turns on the safe defaults below |
| `PATCHPILOT_API_KEYS` | unset | Comma-separated; required in production |
| `PATCHPILOT_ALLOW_RUN_OVERRIDES` | local: on, production: off | May a request loosen the sandbox policy |
| `PATCHPILOT_ALLOW_LOCAL_REPOSITORIES` | local: on, production: off | May a request name a host directory; confine with `PATCHPILOT_LOCAL_REPOSITORY_ROOTS` |
| `PATCHPILOT_WORKER_ENABLED` | `true` | `false` when `patchpilot worker` runs separately |
| `PATCHPILOT_MAX_QUEUED_JOBS` | `200` | Backpressure: a 503 beyond this |
| `PATCHPILOT_LLM_MAX_RETRIES` | `3` | Retries for 429 / 5xx / 529 and dropped connections |
| `PATCHPILOT_RETENTION_DAYS` | unset | Delete finished history older than this |

The same `PATCHPILOT_OPENAI_BASE_URL` adapter drives OpenAI, Ollama, vLLM, LM Studio and
any gateway speaking that format — so a benchmark can compare a frontier model
against one running on the machine under the desk.

---

## CLI

```bash
patchpilot demo                      # offline end-to-end demo
patchpilot serve                     # API + worker
patchpilot worker                    # the worker alone, as its own process
patchpilot run <repo> --issue "..."  # one run, prints the timeline and the diff
patchpilot index <repo>              # index only; --show-symbols to list them
patchpilot bench <dataset> -m <model> [-m <model>]
patchpilot sandbox                   # which backend, and the controls it applies
patchpilot cleanup --older-than 30   # delete old history; --dry-run to preview
patchpilot db upgrade|downgrade|current
```

---

## Development

```bash
pip install -e ".[dev]"
pre-commit install

ruff check .                            # lint
ruff format --check .                   # format
mypy packages apps/api                  # type check
pytest -q                               # Docker tests skip without a daemon
```

```bash
cd apps/web
npm install
npm run lint
npm run test                            # dashboard unit and integration tests
npm run build
```

Each command is on its own line so the block pastes into PowerShell as well as
bash. On Windows, prefix the Python tools with `.\.venv\Scripts\` (for example
`.\.venv\Scripts\python.exe -m pytest -q`) rather than activating the venv.

Tests never touch the network or a real model: the deterministic mock adapters,
the local hash embedder and the in-process vector store cover every path. Docker
sandbox tests skip automatically when no daemon is reachable, and the hardening
flags they assert are *also* asserted statically so the security posture stays
covered either way.

CI runs a tracked-file hygiene gate, backend lint/types/tests, frontend lint/types/tests/build, a migration
up-and-down round trip, the offline demo, a two-model benchmark, both container
builds, the Docker sandbox tests against a real daemon, a boot of the full
`docker compose` stack checked end to end through the dashboard's API proxy, and
a check that the production compose override resolves.

---

## Project status and limitations

This is a working vertical slice, not a product. Stated plainly:

- **Python only.** The parser registry and `CodeParser` protocol are built for
  more, but only Python is implemented and tested.
- **Small-to-medium repositories with existing tests.** A repository with no
  test command is refused, with a reason. The validation command is the entire
  definition of success.
- **Passing tests ≠ correct.** A patch that satisfies the suite can still be
  wrong. That gap is the most interesting unmeasured number in this project, and
  measuring it is on the roadmap.
- **The bundled benchmark is three tasks.** It is a regression test for the
  harness, not evidence about model capability.
- **Repositories without tests.** A Python repo with no tests runs in *no-tests
  mode*: the model must add `tests/test_patchpilot_regression.py`, and the run
  counts as fixed only if those tests fail on the original code and pass with
  the fix. The tests are the model's own, so review them with the patch.
- **GitHub page links work.** A `.../blob/<branch>/path` or `.../tree/<branch>`
  link is cloned as the repository on that branch.
- **The stock sandbox image has no pytest.** Build `infra/sandbox.Dockerfile`
  and set `PATCHPILOT_SANDBOX_IMAGE=patchpilot-sandbox:py3.12`, or pick the
  `local` backend for trusted code.
- **No dependency installation by default.** The sandbox has no network, so
  repositories needing `pip install` need an explicit setup command and
  `network=bridge`.
- **A database queue, not a distributed scheduler.** Any number of worker
  processes can share one database — claims are atomic, and a job whose worker
  dies is requeued once its lease expires — but there is no priority,
  fairness or per-user quota.

[`docs/roadmap.md`](docs/roadmap.md) covers what comes next — GitHub PR
validation, remote sandboxes, TypeScript, a policy engine, enterprise CI — and
what is deliberately excluded (auto-merge, multi-agent decomposition).

## Documentation

| Document | What is in it |
| --- | --- |
| [`docs/architecture.md`](docs/architecture.md) | Components, data flow, state machine, terminal states, why the boundaries fall where they do |
| [`docs/security.md`](docs/security.md) | Threat model, every control, every known limit, hardening roadmap |
| [`docs/evaluation.md`](docs/evaluation.md) | Every metric defined, what each proves, reproducibility, how to add tasks |
| [`docs/roadmap.md`](docs/roadmap.md) | What is next and what is excluded on purpose |
| [`DESIGN.md`](DESIGN.md) | The dashboard's visual system: tokens, colour rules, components |

## License

MIT — see [LICENSE](LICENSE).
