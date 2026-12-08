import { fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import "../src/i18n";
import { AgentStartForm } from "../src/components/agents/AgentStartForm";

/* F35 start form: the versions come from the backend's qualification. A clean version is offered;
   a version with guard warnings is disabled and shows its reason (the backend's cause). */

const qualification = [
  { name: "trend", version: 1, qualified: true, cause: "", reason: "", run_id: "R-clean" },
  { name: "trend", version: 2, qualified: false, cause: "warnings", reason: "the version needs a finished backtest", run_id: null },
];

function respond(url: string): unknown {
  if (url.includes("/api/agents/qualification")) return qualification;
  if (url.includes("/api/strategies")) return [{ name: "trend", latest: 2, versions: 2 }];
  return {};
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("start form qualification", () => {
  it("offers the clean version and disables the guard-warnings one with its reason", async () => {
    const fetched = vi.fn(async (input: RequestInfo | URL) => {
      return new Response(JSON.stringify(respond(String(input))), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetched);
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <AgentStartForm />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("radio", { name: "Supervisor" }));

    const clean = await screen.findByRole("checkbox", { name: /^v1/ });
    expect(clean).toBeEnabled();
    const warned = screen.getByRole("checkbox", { name: /^v2/ });
    expect(warned).toBeDisabled();
    expect(document.getElementById("why-trend@2")?.textContent).toBe("The backtest has guard warnings.");
    expect(document.getElementById("why-trend@1")?.textContent).toBe("Qualified");

    const asked = fetched.mock.calls.map((call) => String(call[0]));
    expect(asked.some((url) => url.includes("/api/agents/qualification?symbols=BTCUSDT"))).toBe(true);
    expect(asked.some((url) => url.includes("/api/runs"))).toBe(false);
  });
});
