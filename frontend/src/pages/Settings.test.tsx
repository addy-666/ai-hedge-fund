import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderWithClient, stubFetch } from "../test/helpers";
import { Settings } from "./Settings";

const CONFIG = { yaml: "engine:\n  mode: SIM\n", sha256: "abc", version_id: null, json_schema: {} };
const TOGGLES = {
  bypass_evidence_gates: false,
  freeform_shadow_enabled: false,
  freeform_include_no_setup: false,
  decay_enabled: false,
  crisis_brake_enabled: false,
  allocator_enabled: false,
  macro_officer_enabled: false,
  incubation_enabled: false,
  copilot_enabled: true,
};

afterEach(() => vi.unstubAllGlobals());

async function edit(text: string) {
  const box = await screen.findByRole("textbox", { name: "config" });
  await userEvent.clear(box);
  await userEvent.type(box, text);
  await userEvent.click(screen.getByRole("button", { name: "Validate & save" }));
}

describe("Settings", () => {
  it("shows field errors from the server", async () => {
    stubFetch({
      "GET /api/config": { body: CONFIG },
      "GET /api/config/toggles": { body: TOGGLES },
      "GET /api/config/versions": { body: [] },
      "PUT /api/config": { status: 422, body: [{ field: "risk.limits", message: "bad value" }] },
    });
    renderWithClient(<Settings />);
    await edit("risk: 1");
    expect(await screen.findByRole("alert")).toHaveTextContent("risk.limits: bad value");
  });

  it("asks for the password on a riskier change, then saves", async () => {
    let puts = 0;
    const calls = stubFetch({
      "GET /api/config": { body: CONFIG },
      "GET /api/config/toggles": { body: TOGGLES },
      "GET /api/config/versions": { body: [] },
      "PUT /api/config": () =>
        ++puts === 1
          ? { status: 403, body: { detail: "reauth_required: this change raises risk" } }
          : { body: { version_id: "v2", changed: true, command_id: "c9" } },
      "POST /api/auth/reauth": { body: { ok: true } },
    });
    renderWithClient(<Settings />);
    await edit("risk: 2");

    await userEvent.type(await screen.findByLabelText("password"), "correct horse battery");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect(await screen.findByRole("status")).toHaveTextContent("saved as version v2");
    expect(calls.filter((c) => c.method === "PUT")).toHaveLength(2);
    expect(calls.find((c) => c.path === "/api/auth/reauth")?.body).toEqual({ password: "correct horse battery" });
  });

  it("saves protection toggle switches directly and prompts re-auth for evidence bypass", async () => {
    let bypassPuts = 0;
    const calls = stubFetch({
      "GET /api/config": { body: CONFIG },
      "GET /api/config/toggles": { body: TOGGLES },
      "GET /api/config/versions": { body: [] },
      "PUT /api/config/toggles": (call) => {
        if ((call.body as Record<string, unknown>)?.bypass_evidence_gates && ++bypassPuts === 1) {
          return { status: 403, body: { detail: "reauth_required: bypass" } };
        }
        return { body: { version_id: "v3", changed: true, command_id: "c10" } };
      },
      "POST /api/auth/reauth": { body: { ok: true } },
    });
    renderWithClient(<Settings />);

    await userEvent.click(await screen.findByRole("switch", { name: "Decay monitor & hibernation" }));
    expect(await screen.findByRole("status")).toHaveTextContent("saved decay_enabled=true");

    await userEvent.click(screen.getByRole("switch", { name: "Bypass E1/E2/G-LLM gates" }));
    await userEvent.type(await screen.findByLabelText("password"), "secret");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByRole("status")).toHaveTextContent("saved bypass_evidence_gates=true");
    expect(calls.filter((c) => c.path === "/api/config/toggles" && c.method === "PUT")).toHaveLength(3);
  });
});
