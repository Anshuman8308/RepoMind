import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import type { ModelInfo, SystemInfo } from "../api/types";
import { ROUTER_FUTURE } from "../router";
import { NewRunPage } from "./NewRunPage";

const navigate = vi.fn();
vi.mock("react-router-dom", async () => {
  const actual = await vi.importActual<typeof import("react-router-dom")>(
    "react-router-dom",
  );
  return { ...actual, useNavigate: () => navigate };
});

const MODELS: ModelInfo[] = [
  {
    id: "router:auto",
    provider: "router",
    model: "auto",
    available: true,
    reason: "Router: picks a model per request and switches when one runs out.",
    is_test_double: false,
    pricing_known: true,
    input_per_mtok: 0,
    output_per_mtok: 0,
  },
  {
    id: "mock:deterministic",
    provider: "mock",
    model: "deterministic",
    available: true,
    reason: "Deterministic test double; runs offline.",
    is_test_double: true,
    pricing_known: true,
    input_per_mtok: 0,
    output_per_mtok: 0,
  },
  {
    id: "openai:gpt-4o",
    provider: "openai",
    model: "gpt-4o",
    available: false,
    reason: "Not configured: set PATCHPILOT_OPENAI_API_KEY to enable.",
    is_test_double: false,
    pricing_known: true,
    input_per_mtok: 2.5,
    output_per_mtok: 10,
  },
];

function system(isolated: boolean): SystemInfo {
  return {
    version: "0.1.0",
    environment: "local",
    database: "sqlite+pysqlite",
    vector_store: "local",
    embedding_provider: "hash",
    default_model: "mock:deterministic",
    max_repair_attempts: 3,
    worker_running: true,
    queued_jobs: 0,
    sandbox: {
      backend: isolated ? "docker" : "local",
      available: true,
      isolated,
      reason: isolated ? "docker daemon 27.0" : "Docker unavailable; no isolation.",
      controls: {},
    },
  };
}

function renderPage() {
  return render(
    <MemoryRouter future={ROUTER_FUTURE}>
      <NewRunPage />
    </MemoryRouter>,
  );
}

describe("NewRunPage", () => {
  beforeEach(() => {
    navigate.mockReset();
    vi.spyOn(api, "models").mockResolvedValue(MODELS);
    vi.spyOn(api, "system").mockResolvedValue(system(true));
  });

  it("offers only Mock Deterministic and a disabled External API", async () => {
    renderPage();
    const mock = await screen.findByRole("option", { name: "Mock Deterministic" });
    expect(mock).toHaveValue("router:auto");
    expect(mock).toBeEnabled();
    expect(screen.getByRole("option", { name: /External API/ })).toBeDisabled();
    expect(screen.getAllByRole("option", { name: /Mock Deterministic|External API/ })).toHaveLength(2);
  });

  it("disables Mock Deterministic when the router is not configured", async () => {
    vi.spyOn(api, "models").mockResolvedValue([{ ...MODELS[0]!, available: false }]);
    renderPage();
    expect(
      await screen.findByRole("option", { name: /Mock Deterministic — not configured/ }),
    ).toBeDisabled();
  });

  it("warns when the sandbox provides no isolation", async () => {
    vi.spyOn(api, "system").mockResolvedValue(system(false));
    renderPage();
    expect(
      await screen.findByText("The sandbox is not isolated on this machine"),
    ).toBeInTheDocument();
  });

  it("fills the form from a bundled fixture", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "calc_service" }));
    expect(screen.getByLabelText(/Repository URL/)).toHaveValue(
      "fixtures/repos/calc_service",
    );
    const issue = screen.getByLabelText("Issue text") as HTMLTextAreaElement;
    expect(issue.value).toContain("ZeroDivisionError");
  });

  it("submits the run and navigates to its detail page", async () => {
    const user = userEvent.setup();
    const create = vi.spyOn(api, "createRun").mockResolvedValue({
      id: "run_created",
    } as never);
    renderPage();

    await user.type(screen.getByLabelText(/Repository URL/), "fixtures/repos/calc_service");
    await user.type(screen.getByLabelText("Issue text"), "percentage(0,0) raises");
    await user.click(screen.getByRole("button", { name: "Start run" }));

    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(create.mock.calls[0]?.[0]).toMatchObject({
      repository_url: "fixtures/repos/calc_service",
      issue_text: "percentage(0,0) raises",
      model: "router:auto",
      max_repair_attempts: 3,
    });
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/runs/run_created"));
  });

  it("keeps to the budget the server allows", async () => {
    vi.spyOn(api, "system").mockResolvedValue({
      ...system(true),
      policy: {
        max_repair_attempts: 2,
        default_timeout_seconds: 90,
        max_timeout_seconds: 300,
        max_memory_mb: 2048,
        max_cpus: 2,
        network: "none",
        run_overrides_allowed: false,
        local_repositories_allowed: false,
        local_sandbox_allowed: false,
      },
    });
    renderPage();

    await waitFor(() => expect(screen.getByLabelText("Repair attempts")).toHaveValue(2));
    expect(screen.getByLabelText("Repair attempts")).toHaveAttribute("max", "2");
    expect(screen.getByLabelText("Command timeout (s)")).toHaveValue(90);
    expect(screen.getByRole("option", { name: /local \(no isolation\)/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: "calc_service" })).toBeDisabled();
    expect(screen.getByText(/accepts git URLs only/)).toBeInTheDocument();
  });

  it("keeps the submit button disabled until a repository is given", async () => {
    renderPage();
    expect(await screen.findByRole("button", { name: "Start run" })).toBeDisabled();
  });
  it("starts a bug hunt without any issue text", async () => {
    const createHunt = vi.spyOn(api, "createHunt").mockResolvedValue({
      id: "job_hunt",
      status: "queued",
      error: null,
      repository_url: "https://github.com/o/r",
      branch: null,
      model: "mock:deterministic",
      focus: null,
      created_at: "2026-11-15T00:00:00Z",
      finished_at: null,
      files_scanned: [],
      rejected: [],
      runs: [],
      verified: 0,
      discovery_input_tokens: 0,
      discovery_output_tokens: 0,
    });
    const createRun = vi.spyOn(api, "createRun");
    renderPage();
    const user = userEvent.setup();

    await user.click(screen.getByRole("radio", { name: /find bugs/i }));
    expect(screen.queryByLabelText(/issue text/i)).not.toBeInTheDocument();
    await user.type(screen.getByLabelText(/repository url/i), "https://github.com/o/r");
    await user.type(screen.getByLabelText(/what to look for/i), "edge cases");
    await user.click(screen.getByRole("button", { name: /start bug hunt/i }));

    await waitFor(() => expect(createHunt).toHaveBeenCalledTimes(1));
    const payload = createHunt.mock.calls[0]![0];
    expect(payload.repository_url).toBe("https://github.com/o/r");
    expect(payload.focus).toBe("edge cases");
    expect(payload.max_findings).toBe(3);
    expect("issue_text" in payload).toBe(false);
    expect(createRun).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith("/hunts/job_hunt");
  });
});
