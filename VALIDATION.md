# Validation record

Validation was performed in a fresh Linux Python 3.12 virtual environment with local, offline mock repair fixtures. The frontend was installed from the lockfile and built with Node 24. GitHub Actions uses Node 22, which was not available in this environment.

| Check | Observed result |
| --- | --- |
| Backend Ruff lint | Passed |
| Ruff formatting | Passed |
| Backend mypy | Passed; 72 source files |
| Backend pytest (CI command with coverage) | 607 passed, 4 Docker-dependent skips, 0 failures |
| Coverage command | 92% total over measured application and test files |
| Frontend ESLint | Passed |
| Frontend Vitest | 39 passed |
| Frontend TypeScript and Vite production build | Passed |
| Database upgrade/downgrade/upgrade | Passed |
| Reference patch generation | Passed; no changes |
| Deterministic offline CLI demo | Passed, 3/3 fixtures |
| Offline benchmark | Completed; deterministic mock 3/3, intentionally failing stubborn mock 0/3 |
| Docker image builds and Compose | Not run; Docker daemon unavailable |

The original archive's Git index contained 6,633 files under `.venv-win`. The uploaded screenshot does not identify the exact failed CI step, but tracking a virtual environment would cause repository hygiene and potentially lint/format checks to fail. The updated archive omits those files and prevents them from being tracked again.

The initial test attempt installed dependencies into the host user site directory, which was unavailable inside the scrubbed subprocess test environment. Repeating the same CI command using a dedicated virtual environment resolved that local setup issue.

Live model-provider calls were not performed. No real credentials are included in this clean source distribution. Rotate any credentials that may have been shared previously. The CI job is not verified on GitHub until the new repository is pushed and its Actions run completes.

