import { describe, expect, it } from "vitest";
import { LIVE, PARTIAL, RESUMABLE } from "./states";
import { stateLabelOf, usesServerLabel } from "./format";

describe("sets shared by the actions", () => {
  it("capped can be messaged; done cannot", () => {
    expect(RESUMABLE.has("capped")).toBe(true);
    expect(RESUMABLE.has("done")).toBe(false);
  });
  it("PARTIAL is capped, failed, blocked, interrupted", () => {
    expect([...PARTIAL].sort()).toEqual(["blocked", "capped", "failed", "interrupted"]);
  });
  it("LIVE includes blocked", () => { expect(LIVE.has("blocked")).toBe(true); });
});

describe("state label shown once", () => {
  it("review and capped use the server label, so no second pill", () => {
    expect(usesServerLabel("review")).toBe(true);
    expect(usesServerLabel("capped")).toBe(true);
    expect(usesServerLabel("failed")).toBe(false);
    expect(stateLabelOf({ state: "capped", display: { tone: "attention", label: "Capped" } as never })).toBe("Capped");
  });
});
