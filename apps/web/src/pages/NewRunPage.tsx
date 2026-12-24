/** Run creation: fix a described issue, or hunt for bugs nobody has reported. */

import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import { api } from "../api/client";
import { useResource, useSubmit } from "../api/hooks";
import type { CreateRunRequest } from "../api/types";

type Mode = "issue" | "hunt";
import { ErrorBanner, Loading } from "../components/common";

// The New Run form offers exactly two choices. "Mock Deterministic" runs on the
// free model router; "External API" is a placeholder that is not wired up yet.
const ROUTER_MODEL = "router:auto";
const EXTERNAL_API = "external";

const FIXTURES = [
  {
    label: "calc_service — ZeroDivisionError on an empty bucket",
    repository: "fixtures/repos/calc_service",
    issue:
      "## Summary\n\n`calc_service.operations.percentage()` raises `ZeroDivisionError` " +
      "whenever a bucket expected zero items.\n\n## Reproduction\n\n```python\n" +
      "from calc_service.operations import percentage\npercentage(0, 0)  # ZeroDivisionError\n```\n\n" +
      "## Expected\n\nAn empty bucket expected nothing and missed nothing, so it should report 0.0%.",
  },
  {
    label: "text_pipeline — punctuation splits word counts",
    repository: "fixtures/repos/text_pipeline",
    issue:
      "## Summary\n\n`text_pipeline.analytics.top_words()` counts `\"Ship.\"`, `\"Ship,\"` and " +
      "`\"ship\"` as three different tokens, so vocabulary sizes are inflated.\n\n" +
      "## Expected\n\nThey are the same token. The analytics module looks right; the counting " +
      "happens downstream of whatever produces the tokens.",
  },
  {
    label: "task_queue — paginate() skips the first page",
    repository: "fixtures/repos/task_queue",
    issue:
      "## Summary\n\n`task_queue.pagination.paginate()` documents 1-indexed pages, but " +
      "`page=1` returns the second page of results.\n\n## Expected\n\n`page=1` returns the " +
      "first `per_page` items. The 1-indexed contract is correct and should not change.",
  },
];

export function NewRunPage(): JSX.Element {
  const navigate = useNavigate();
  const models = useResource(() => api.models(), []);
  const routerReady =
    models.data?.some((model) => model.id === ROUTER_MODEL && model.available) ?? false;
  const system = useResource(() => api.system(), []);

  const [form, setForm] = useState<CreateRunRequest>({
    repository_url: "",
    branch: null,
    commit_sha: null,
    issue_number: null,
    issue_title: null,
    issue_text: "",
    model: ROUTER_MODEL,
    max_repair_attempts: 3,
    validation_command: null,
    setup_command: null,
    lint_command: null,
    typecheck_command: null,
    sandbox_backend: "auto",
    timeout_seconds: 180,
    retrieval_top_k: 12,
  });

  const [mode, setMode] = useState<Mode>("issue");
  const [focus, setFocus] = useState("");
  const [maxFindings, setMaxFindings] = useState(3);

  const runSubmit = useSubmit(api.createRun);
  const huntSubmit = useSubmit(api.createHunt);
  const submitting = runSubmit.submitting || huntSubmit.submitting;
  const error = mode === "hunt" ? huntSubmit.error : runSubmit.error;
  const policy = system.data?.policy;
  const timeoutTouched = useRef(false);

  // The server decides the budget: start from its defaults and stay within its
  // caps, so the form never offers a value the API would refuse.
  useEffect(() => {
    if (!policy) return;
    setForm((previous) => ({
      ...previous,
      max_repair_attempts: Math.min(previous.max_repair_attempts, policy.max_repair_attempts),
      timeout_seconds: timeoutTouched.current
        ? Math.min(previous.timeout_seconds, policy.max_timeout_seconds)
        : policy.default_timeout_seconds,
      sandbox_backend:
        previous.sandbox_backend === "local" && !policy.local_sandbox_allowed
          ? "auto"
          : previous.sandbox_backend,
    }));
  }, [policy]);

  function update<K extends keyof CreateRunRequest>(key: K, value: CreateRunRequest[K]) {
    setForm((previous) => ({ ...previous, [key]: value }));
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    const payload: CreateRunRequest = {
      ...form,
      issue_text: form.issue_text?.trim() || null,
      validation_command: form.validation_command?.trim() || null,
      setup_command: form.setup_command?.trim() || null,
      branch: form.branch?.trim() || null,
      commit_sha: form.commit_sha?.trim() || null,
    };
    if (mode === "hunt") {
      const { issue_number, issue_title, issue_text, ...rest } = payload;
      void issue_number;
      void issue_title;
      void issue_text;
      const hunt = await huntSubmit.submit({
        ...rest,
        focus: focus.trim() || null,
        max_findings: maxFindings,
      });
      if (hunt) navigate(`/hunts/${hunt.id}`);
      return;
    }
    const created = await runSubmit.submit(payload);
    if (created) navigate(`/runs/${created.id}`);
  }

  const sandbox = system.data?.sandbox;

  return (
    <>
      <div className="page-header">
        <h1>New run</h1>
        <p>
          Point RepoMind at a repository. Describe an issue to fix it, or let
          RepoMind hunt for bugs nobody has reported. Everything runs in the
          background; you will land on a page that updates as it goes.
        </p>
      </div>

      <div className="button-row" role="radiogroup" aria-label="What to do">
        <button
          type="button"
          role="radio"
          aria-checked={mode === "issue"}
          className={mode === "issue" ? "primary" : ""}
          onClick={() => setMode("issue")}
        >
          Fix an issue
        </button>
        <button
          type="button"
          role="radio"
          aria-checked={mode === "hunt"}
          className={mode === "hunt" ? "primary" : ""}
          onClick={() => setMode("hunt")}
        >
          Find bugs (no issue needed)
        </button>
      </div>

      {sandbox && !sandbox.isolated && sandbox.available ? (
        <div className="banner banner-warn" role="status">
          <strong>The sandbox is not isolated on this machine</strong>
          <p>
            {sandbox.reason} Generated code will run as your user. Only use
            repositories you trust until Docker is available.
          </p>
        </div>
      ) : null}
      {sandbox && !sandbox.available ? (
        <div className="banner banner-error" role="alert">
          <strong>No usable sandbox backend</strong>
          <p>{sandbox.reason}</p>
        </div>
      ) : null}

      {error ? <ErrorBanner error={error} /> : null}

      <form onSubmit={handleSubmit}>
        <div className="grid grid-2">
          <div className="card">
            <h2>{mode === "hunt" ? "Repository" : "Repository and issue"}</h2>

            <div className="field">
              <label htmlFor="repository">Repository URL or local path</label>
              <input
                id="repository"
                name="repository"
                required
                value={form.repository_url}
                placeholder="https://github.com/owner/repo (a file or folder link works too)"
                onChange={(event) => update("repository_url", event.target.value)}
              />
              <p className="hint">
                Public HTTPS URLs are cloned and pinned to a commit SHA. Local
                directories are copied and pinned by content digest.
              </p>
            </div>

            <div className="row">
              <div className="field" style={{ flex: 1 }}>
                <label htmlFor="branch">Branch (optional)</label>
                <input
                  id="branch"
                  value={form.branch ?? ""}
                  onChange={(event) => update("branch", event.target.value)}
                />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label htmlFor="commit">Commit SHA (optional)</label>
                <input
                  id="commit"
                  value={form.commit_sha ?? ""}
                  onChange={(event) => update("commit_sha", event.target.value)}
                />
              </div>
            </div>

            {mode === "hunt" ? (
              <>
                <div className="field">
                  <label htmlFor="focus">What to look for (optional)</label>
                  <textarea
                    id="focus"
                    value={focus}
                    placeholder="e.g. functions whose behaviour does not match their names, edge cases in parsing"
                    onChange={(event) => setFocus(event.target.value)}
                  />
                  <p className="hint">
                    The model reviews the most bug-prone files and lists suspected
                    defects. Each one is then repaired in its own run and counts as
                    found only if a new test fails on the original code and passes
                    with the fix.
                  </p>
                </div>
                <div className="field">
                  <label htmlFor="max-findings">Suspected bugs to verify</label>
                  <input
                    id="max-findings"
                    type="number"
                    min={1}
                    max={10}
                    value={maxFindings}
                    onChange={(event) => setMaxFindings(Number(event.target.value))}
                  />
                  <p className="hint">
                    Each one is a full repair run; on a free-tier model quota, keep
                    this small.
                  </p>
                </div>
              </>
            ) : (
            <>
            <div className="field">
              <label htmlFor="issue-number">GitHub issue number (optional)</label>
              <input
                id="issue-number"
                type="number"
                min={1}
                value={form.issue_number ?? ""}
                onChange={(event) =>
                  update(
                    "issue_number",
                    event.target.value ? Number(event.target.value) : null,
                  )
                }
              />
              <p className="hint">
                Only used when the issue text below is empty. Works without a
                token for public repositories.
              </p>
            </div>

            <div className="field">
              <label htmlFor="issue-text">Issue text</label>
              <textarea
                id="issue-text"
                value={form.issue_text ?? ""}
                placeholder="Paste the bug report here. Steps to reproduce and expected behaviour help a lot."
                onChange={(event) => update("issue_text", event.target.value)}
              />
            </div>

            <fieldset disabled={policy ? !policy.local_repositories_allowed : false}>
              <legend>Load a bundled fixture</legend>
              <div className="button-row">
                {FIXTURES.map((fixture) => (
                  <button
                    key={fixture.repository}
                    type="button"
                    onClick={() => {
                      update("repository_url", fixture.repository);
                      update("issue_text", fixture.issue);
                    }}
                  >
                    {fixture.label.split(" — ")[0]}
                  </button>
                ))}
              </div>
              <p className="hint">
                {policy && !policy.local_repositories_allowed
                  ? "This server accepts git URLs only, so the bundled fixtures (local paths) are unavailable."
                  : "Three offline bug-fix tasks that need no API key and no network."}
              </p>
            </fieldset>
            </>
            )}
          </div>

          <div className="card">
            <h2>Model and budget</h2>

            <div className="field">
              <label htmlFor="model">Model</label>
              {models.initialLoading ? (
                <Loading label="Loading models" />
              ) : models.error ? (
                <ErrorBanner error={models.error} onRetry={models.refresh} />
              ) : (
                <>
                  <select
                    id="model"
                    value={form.model}
                    onChange={(event) => update("model", event.target.value)}
                  >
                    <option value={ROUTER_MODEL} disabled={!routerReady}>
                      Mock Deterministic{routerReady ? "" : " — not configured"}
                    </option>
                    <option value={EXTERNAL_API} disabled>
                      External API — not connected
                    </option>
                  </select>
                  <p className="hint">
                    {models.data?.find((model) => model.id === ROUTER_MODEL)?.reason}
                  </p>
                </>
              )}
            </div>

            <div className="row">
              <div className="field" style={{ flex: 1 }}>
                <label htmlFor="attempts">Repair attempts</label>
                <input
                  id="attempts"
                  type="number"
                  min={1}
                  max={policy?.max_repair_attempts ?? 10}
                  value={form.max_repair_attempts}
                  onChange={(event) =>
                    update("max_repair_attempts", Number(event.target.value))
                  }
                />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label htmlFor="topk">Retrieved chunks</label>
                <input
                  id="topk"
                  type="number"
                  min={1}
                  max={60}
                  value={form.retrieval_top_k}
                  onChange={(event) => update("retrieval_top_k", Number(event.target.value))}
                />
              </div>
            </div>

            <div className="field">
              <label htmlFor="validation">Validation command</label>
              <input
                id="validation"
                value={form.validation_command ?? ""}
                placeholder="python -m pytest -q  (discovered automatically when empty)"
                onChange={(event) => update("validation_command", event.target.value)}
              />
              <p className="hint">
                This is the command that decides pass or fail. Left empty,
                RepoMind discovers it from the project configuration.
              </p>
            </div>

            <div className="field">
              <label htmlFor="setup">Setup command (optional)</label>
              <input
                id="setup"
                value={form.setup_command ?? ""}
                placeholder="pip install -e ."
                onChange={(event) => update("setup_command", event.target.value)}
              />
              <p className="hint">
                Left empty, declared dependencies are installed automatically when
                the server allows network during setup; tests never get network.
              </p>
            </div>

            <div className="row">
              <div className="field" style={{ flex: 1 }}>
                <label htmlFor="backend">Sandbox backend</label>
                <select
                  id="backend"
                  value={form.sandbox_backend}
                  onChange={(event) =>
                    update(
                      "sandbox_backend",
                      event.target.value as CreateRunRequest["sandbox_backend"],
                    )
                  }
                >
                  <option value="auto">auto (prefer Docker)</option>
                  <option value="docker">docker</option>
                  <option
                    value="local"
                    disabled={policy ? !policy.local_sandbox_allowed : false}
                  >
                    local (no isolation)
                    {policy && !policy.local_sandbox_allowed ? " — disabled on this server" : ""}
                  </option>
                </select>
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label htmlFor="timeout">Command timeout (s)</label>
                <input
                  id="timeout"
                  type="number"
                  min={10}
                  max={policy?.max_timeout_seconds ?? 3600}
                  value={form.timeout_seconds}
                  onChange={(event) => {
                    timeoutTouched.current = true;
                    update("timeout_seconds", Number(event.target.value));
                  }}
                />
              </div>
            </div>

            <div className="button-row">
              <button
                type="submit"
                className="primary"
                disabled={submitting || !form.repository_url.trim()}
              >
                {submitting ? "Queueing…" : mode === "hunt" ? "Start bug hunt" : "Start run"}
              </button>
              <span className="faint">
                Every patch needs human review before you merge it.
              </span>
            </div>
          </div>
        </div>
      </form>
    </>
  );
}
