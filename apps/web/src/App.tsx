import { NavLink, Navigate, Route, Routes } from "react-router-dom";

import { api } from "./api/client";
import { useResource } from "./api/hooks";
import { AlertIcon, CheckIcon, PlusIcon, ShieldIcon } from "./components/icons";
import { BenchmarkDetailPage } from "./pages/BenchmarkDetailPage";
import { BenchmarksPage } from "./pages/BenchmarksPage";
import { HuntDetailPage, HuntsPage } from "./pages/HuntPages";
import { NewRunPage } from "./pages/NewRunPage";
import { RunDetailPage } from "./pages/RunDetailPage";
import { RunsPage } from "./pages/RunsPage";

function SystemIndicator(): JSX.Element {
  const system = useResource(() => api.system(), [], { pollMs: 15000 });
  if (system.error) {
    return (
      <span className="label label-warn" title={system.error.remediation ?? undefined}>
        <AlertIcon /> {system.error.status === 401 ? "API key needed" : "API unreachable"}
      </span>
    );
  }
  if (!system.data) {
    return <span className="label label-neutral">connecting…</span>;
  }
  const { sandbox, worker_running, queued_jobs, version } = system.data;
  return (
    <>
      <span
        className={sandbox.isolated ? "label label-neutral" : "label label-warn"}
        title={sandbox.reason}
      >
        {sandbox.isolated ? <ShieldIcon /> : <AlertIcon />}
        sandbox {sandbox.backend}
        {sandbox.isolated ? "" : " · not isolated"}
      </span>
      <span className={worker_running ? "label label-neutral" : "label label-warn"}>
        {worker_running ? <CheckIcon /> : <AlertIcon />}
        worker {worker_running ? "up" : "down"}
        {queued_jobs > 0 ? ` · ${queued_jobs} queued` : ""}
      </span>
      <span className="faint mono">v{version}</span>
    </>
  );
}

export function App(): JSX.Element {
  return (
    <div className="app">
      <header className="topbar">
        <NavLink to="/runs" className="brand" aria-label="RepoMind, all runs">
          <svg className="brand-mark" viewBox="0 0 24 24" aria-hidden="true">
            <rect className="brand-tile" x="1" y="1" width="22" height="22" rx="7" />
            <path className="brand-route" d="M5 17.5c3-1 4.5-4 7-6.5s5-3.5 7-3.5" />
            <path className="brand-plane" d="m19.5 5.5-4.2 1.3 1.6 1.2-.4 2z" />
          </svg>
          RepoMind
        </NavLink>
        <nav className="nav" aria-label="Main">
          <NavLink to="/runs">Runs</NavLink>
          <NavLink to="/hunts">Bug hunts</NavLink>
          <NavLink to="/benchmarks">Benchmarks</NavLink>
        </nav>
        <NavLink to="/new" className="button primary nav-new">
          <PlusIcon /> New run
        </NavLink>
        <div className="topbar-right">
          <SystemIndicator />
        </div>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Navigate to="/runs" replace />} />
          <Route path="/new" element={<NewRunPage />} />
          <Route path="/runs" element={<RunsPage />} />
          <Route path="/runs/:runId" element={<RunDetailPage />} />
          <Route path="/hunts" element={<HuntsPage />} />
          <Route path="/hunts/:huntId" element={<HuntDetailPage />} />
          <Route path="/benchmarks" element={<BenchmarksPage />} />
          <Route path="/benchmarks/:benchmarkId" element={<BenchmarkDetailPage />} />
          <Route
            path="*"
            element={
              <div className="empty">
                <div>
                  <h3>Page not found</h3>
                  <p>
                    <NavLink to="/runs">Back to runs</NavLink>
                  </p>
                </div>
              </div>
            }
          />
        </Routes>
      </main>
    </div>
  );
}
