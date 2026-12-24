/** Bug hunts: suspected defects found by review, and whether each was proven. */

import { Link, useParams } from "react-router-dom";

import { api } from "../api/client";
import { useResource } from "../api/hooks";
import type { Hunt, HuntRun } from "../api/types";
import {
  EmptyState,
  ErrorBanner,
  formatNumber,
  formatTime,
  Loading,
  StatusBadge,
} from "../components/common";

const ACTIVE = new Set(["queued", "running", "pending", "ingest", "index", "retrieve", "plan"]);

function huntIsActive(hunt: Hunt): boolean {
  return (
    hunt.status === "queued" ||
    hunt.status === "running" ||
    hunt.runs.some((run) => ACTIVE.has(run.status))
  );
}

function verdict(run: HuntRun): string {
  if (run.status === "fixed") return "Proven and fixed";
  if (ACTIVE.has(run.status)) return "Verifying…";
  return "Not proven";
}

function repoName(url: string): string {
  return url.replace(/\.git$/, "").split("/").slice(-2).join("/");
}

export function HuntDetailPage(): JSX.Element {
  const { huntId = "" } = useParams();
  const hunt = useResource(() => api.getHunt(huntId), [huntId], { pollMs: 4000 });

  if (hunt.initialLoading) return <Loading label="Loading bug hunt" />;
  if (hunt.error) return <ErrorBanner error={hunt.error} onRetry={hunt.refresh} />;
  if (!hunt.data) return <EmptyState title="Bug hunt not found" />;

  const data = hunt.data;
  const discovering = data.status === "queued" || data.status === "running";

  return (
    <>
      <header className="change-head">
        <div className="change-title">
          <p className="change-id mono">
            <Link to="/hunts">Bug hunts</Link> / {data.id}
          </p>
          <h1>{repoName(data.repository_url)}</h1>
          <p className="change-meta">
            <span className="mono">{data.model}</span>
            {data.branch ? <span className="mono">branch {data.branch}</span> : null}
            <span>started {formatTime(data.created_at, { seconds: false })}</span>
          </p>
          {data.focus ? <p className="faint">Looking for: {data.focus}</p> : null}
        </div>
        <div className="change-actions">
          <StatusBadge status={discovering ? data.status : huntIsActive(data) ? "running" : "succeeded"} />
        </div>
      </header>

      {data.error ? (
        <div className="banner banner-error" role="alert">
          <strong>The hunt failed</strong>
          <p>{data.error}</p>
        </div>
      ) : null}

      {discovering ? (
        <div className="card">
          <Loading label="Reviewing the most bug-prone files" />
          <p className="hint">
            The repository is being cloned and ranked, then the model reviews the
            top files. Each suspected bug will appear here with its own verification run.
          </p>
        </div>
      ) : (
        <>
          <div className="grid grid-2">
            <div className="card">
              <h2>Result</h2>
              <p>
                <strong>{data.verified}</strong> of {data.runs.length} suspected bug(s)
                proven so far. A bug counts as proven only when a new test fails on the
                original code and passes with the fix.
              </p>
              <p className="hint">
                Discovery used {formatNumber(data.discovery_input_tokens)} input and{" "}
                {formatNumber(data.discovery_output_tokens)} output tokens
                {data.reviewed_by?.length ? `, answered by ${data.reviewed_by.join(", ")}` : ""}.
              </p>
            </div>
            <div className="card">
              <h2>Files reviewed</h2>
              {data.files_scanned.length ? (
                <ul className="mono">
                  {data.files_scanned.map((path) => (
                    <li key={path}>{path}</li>
                  ))}
                </ul>
              ) : (
                <p className="faint">No Python source files with functions were found.</p>
              )}
              {data.rejected.length ? (
                <details>
                  <summary>{data.rejected.length} claim(s) dropped as unverifiable</summary>
                  <ul>
                    {data.rejected.map((reason, index) => (
                      <li key={index}>{reason}</li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </div>
          </div>

          {data.runs.length === 0 ? (
            <EmptyState title="No suspected bugs">
              The model found nothing it could point at in the reviewed files. Try a
              focus hint, or a stronger model.
            </EmptyState>
          ) : (
            <div className="card">
              <h2>Suspected bugs</h2>
              <table>
                <thead>
                  <tr>
                    <th>Where</th>
                    <th>What</th>
                    <th>Confidence</th>
                    <th>Verdict</th>
                  </tr>
                </thead>
                <tbody>
                  {data.runs.map((run) => (
                    <tr key={run.run_id}>
                      <td className="mono">
                        {run.finding.path}:{run.finding.line}
                        <br />
                        <span className="faint">{run.finding.symbol}</span>
                      </td>
                      <td>
                        <strong>{run.finding.title}</strong>
                        <p className="hint">{run.finding.description}</p>
                      </td>
                      <td>{Math.round(run.finding.confidence * 100)}%</td>
                      <td>
                        <Link to={`/runs/${run.run_id}`}>{verdict(run)}</Link>
                        <br />
                        <StatusBadge status={run.status} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="hint">
                Open a run to see the patch, the regression tests the model wrote, and
                every step. Review the tests as part of the change: they are the model's own.
              </p>
            </div>
          )}
        </>
      )}
    </>
  );
}

export function HuntsPage(): JSX.Element {
  const hunts = useResource(() => api.listHunts(), [], { pollMs: 8000 });
  if (hunts.initialLoading) return <Loading label="Loading bug hunts" />;
  if (hunts.error) return <ErrorBanner error={hunts.error} onRetry={hunts.refresh} />;

  return (
    <>
      <div className="page-header">
        <h1>Bug hunts</h1>
        <p>
          Hunts look for bugs nobody reported. Start one from{" "}
          <Link to="/new">New run → Find bugs</Link>.
        </p>
      </div>
      {!hunts.data?.length ? (
        <EmptyState title="No bug hunts yet">
          Paste any public GitHub repository link and choose “Find bugs”.
        </EmptyState>
      ) : (
        <div className="card">
          <table>
            <thead>
              <tr>
                <th>Repository</th>
                <th>Model</th>
                <th>Proven</th>
                <th>Started</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {hunts.data.map((hunt) => (
                <tr key={hunt.id}>
                  <td>
                    <Link to={`/hunts/${hunt.id}`}>{repoName(hunt.repository_url)}</Link>
                  </td>
                  <td className="mono">{hunt.model}</td>
                  <td>
                    {hunt.verified} / {hunt.runs.length}
                  </td>
                  <td>{formatTime(hunt.created_at, { seconds: false })}</td>
                  <td>
                    <StatusBadge status={hunt.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
