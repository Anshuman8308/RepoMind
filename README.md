# RepoMind – AI Code Repair Agent

RepoMind is an agentic AI platform designed to automatically identify, debug, and resolve software bugs across GitHub repositories.

It combines Large Language Models (LLMs), Hybrid Retrieval-Augmented Generation (RAG), static code analysis, and automated testing to generate and validate code patches.

Instead of sending the entire codebase to an LLM, RepoMind retrieves relevant source code, generates targeted solutions, and uses test feedback to improve the generated patches.

## Key Features

- **Agentic AI:** Stateful AI agent workflows orchestrated using LangGraph.
- **Hybrid RAG:** Combines semantic search, lexical matching, and dependency-aware retrieval.
- **Code Understanding:** AST-based extraction of functions, classes, imports, and dependencies.
- **Context Optimization:** Ranked retrieval and dynamic context budgeting to reduce irrelevant LLM input.
- **Automated Bug Localization:** Identifies relevant source files and functions.
- **Patch Generation:** Generates targeted code fixes using LLMs.
- **Docker Sandbox:** Executes and validates generated patches in isolated containers when available.
- **Feedback-Driven Repairs:** Analyzes failed tests and retries repairs within a configurable budget.
- **Interactive Dashboard:** Visualizes agent execution, code changes, and test results.
- **Model Evaluation:** Compares AI models using repeatable benchmark tasks.

## Architecture

```mermaid
flowchart TD
    A[GitHub Repository and Issue] --> B[Repository Ingestion]
    B --> C[AST Parsing and Code Indexing]
    C --> D[Hybrid RAG and Dependency Graph]
    D --> E[LLM Repair Planning]
    E --> F[Patch Generation]
    F --> G[Patch Validation]
    G --> H[Sandbox Testing]
    H --> I{Tests Passed?}
    I -->|Yes| J[Verified Patch for Review]
    I -->|No - Retries Available| K[Failure Analysis]
    K --> D
    I -->|Budget Exhausted| L[Unresolved Issue Report]
```

## How It Works

1. The user provides a repository URL and a bug description.
2. The repository is ingested and indexed.
3. AST parsing extracts structural information from source files.
4. Hybrid RAG retrieves relevant code using semantic similarity, lexical matching, and dependency relationships.
5. LangGraph manages the stateful AI agent workflow.
6. The LLM analyzes the retrieved context and generates a targeted patch.
7. The patch is validated and tested inside a sandbox.
8. Failed tests provide feedback for subsequent repair attempts.
9. The proposed patch, execution logs, and validation results are displayed for developer review.

## Tech Stack

| Component | Technologies |
|-----------|-------------|
| Frontend | React.js, TypeScript, Vite |
| Backend | Python, FastAPI, REST APIs |
| AI Orchestration | LangGraph, LLMs |
| Retrieval | Hybrid RAG, Semantic Embeddings, Cosine Similarity |
| Vector Database | Qdrant |
| Code Analysis | Python AST, Dependency Graphs |
| Database | SQLAlchemy, Alembic |
| Testing | Pytest, Vitest |
| Infrastructure | Docker, GitHub Actions |

## Getting Started

### Prerequisites

- Python 3.12+
- Node.js 22+
- Git
- Docker (recommended)

### Clone the Repository

```bash
git clone https://github.com/Anshuman8308/RepoMind.git
cd RepoMind
```

### Run Using Docker

```bash
docker compose -f infra/docker-compose.yml up --build
```

- Frontend: http://localhost:5173
- API Documentation: http://localhost:8000/docs

### Run Locally

Backend (Windows PowerShell):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\repomind.exe serve
```

Frontend (separate terminal):

```bash
cd apps/web
npm ci
npm run dev
```

Configure optional LLM provider credentials using the environment template. Never commit API keys or access tokens.

## Testing and Quality Assurance

Backend:

```bash
ruff check .
ruff format --check .
mypy packages apps/api
pytest -q
```

Frontend:

```bash
cd apps/web
npm ci
npm run lint
npm run test
npm run build
```

The testing strategy covers:

- API validation
- Repository indexing
- RAG retrieval
- Patch validation
- Error handling
- Agent state transitions
- Sandbox execution
- Feedback-driven repair workflows

Offline mock models allow repeatable testing without requiring live LLM API calls.

## Engineering Challenges

- Retrieving relevant code from large repositories.
- Optimizing LLM context consumption.
- Understanding relationships between source files and functions.
- Safely executing AI-generated code.
- Preventing infinite repair loops.
- Validating generated patches through automated testing.

## Future Improvements

- Support for additional programming languages.
- Incremental repository indexing.
- Improved retrieval ranking.
- Extended model evaluation benchmarks.
- Human-in-the-loop approval workflows.

## Limitations

AI-generated patches require human review. Passing automated tests does not guarantee complete correctness. Use isolated Docker execution for untrusted code.

Applicable third-party copyright and license notices must be retained.
