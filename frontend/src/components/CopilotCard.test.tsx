import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderWithClient, stubFetch } from "../test/helpers";
import { CopilotCard } from "./CopilotCard";

afterEach(() => vi.unstubAllGlobals());

describe("CopilotCard", () => {
  it("renders redacted briefing and answers questions", async () => {
    let gets = 0;
    stubFetch({
      "GET /api/copilot": () => ({
        body: {
          enabled: true,
          headline: "SIM RUNNING | eq 10000 | day 0 | DD 0%",
          markdown: "# AI Fund Daily Briefing\n- State: RUNNING",
          metrics: { state: "RUNNING" },
          answer: ++gets >= 2 ? "LLM spend today: $0 of $5 budget." : null,
        },
      }),
    });
    renderWithClient(<CopilotCard />);
    expect(await screen.findByLabelText("copilot briefing")).toHaveTextContent("Daily Briefing");
    await userEvent.type(screen.getByLabelText("copilot question"), "LLM spend?");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByRole("status")).toHaveTextContent("LLM spend today: $0 of $5 budget.");
  });

  it("shows disabled note when copilot_enabled is false", async () => {
    stubFetch({
      "GET /api/copilot": {
        body: { enabled: false, headline: "disabled", markdown: "", metrics: {}, answer: null },
      },
    });
    renderWithClient(<CopilotCard />);
    expect(await screen.findByText(/protection\.copilot_enabled: false/)).toBeInTheDocument();
  });
});
