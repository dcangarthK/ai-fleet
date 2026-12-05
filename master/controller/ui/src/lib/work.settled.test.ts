import { describe, expect, it } from "vitest";
import { deriveChain, gateRounds, gateText, type DetailAttempt } from "./work";

const att = (o: Partial<DetailAttempt>): DetailAttempt => ({
  id: "t", parent_id: null, title: null, state: "done", kind: null, stage: null, agent: "claude", model: null, account: null, account_label: null,
  node: null, branch: null, created_at: 1, ended_at: 2, gate: null, exit_code: 0, verdict: null, resolution: null, superseded_by: null, result_excerpt: "", tokens: null, ...o,
});
const noResult = { passed: null as unknown as boolean, tail: "" };

describe("settled attempts never read as running", () => {
  const settled = ["review", "failed", "blocked", "interrupted", "done", "cancelled", "capped"];
  it.each(settled)("%s with passed: null says the gate did not finish", (state) => {
    const attempts = [att({ stage: "build", state, gate: noResult })];
    expect(gateText(gateRounds(attempts))).toEqual({ text: "Gate did not finish", tone: "bad" });
    const stage = deriveChain({ attempts, chain: null }).find((s) => s.name === "gate");
    expect(stage).toMatchObject({ detail: "did not finish", status: "bad" });
  });
  it("a working attempt with passed: null still reads running", () => {
    const attempts = [att({ stage: "build", state: "working", gate: noResult })];
    expect(gateText(gateRounds(attempts)).text).toBe("Gate running");
    expect(deriveChain({ attempts, chain: null }).find((s) => s.name === "gate")?.detail).toBe("running");
  });
});
