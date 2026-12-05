import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { GateSummary } from "./GateSummary";
import { gateRounds, type DetailAttempt } from "../../lib/work";

const att = (state: string, gate: DetailAttempt["gate"]): DetailAttempt => ({
  id: "t", parent_id: null, title: null, state, kind: null, stage: "build", agent: "claude", model: null, account: null, account_label: null,
  node: null, branch: null, created_at: 1, ended_at: 2, gate, exit_code: 0, verdict: null, resolution: null, superseded_by: null, result_excerpt: "", tokens: null,
});

describe("Work detail gate line", () => {
  it("says the gate did not finish for a settled attempt with no result", () => {
    const h = renderToStaticMarkup(<GateSummary gate={gateRounds([att("failed", { passed: null as unknown as boolean, tail: "" })])} />);
    expect(h).toContain("did not finish");
    expect(h).not.toMatch(/running/i);
  });
  it("says passed for a passed gate", () => {
    expect(renderToStaticMarkup(<GateSummary gate={gateRounds([att("done", { passed: true, tail: "" })])} />)).toContain("Latest: passed");
  });
  it("says timed out for a timed_out gate, not did not finish", () => {
    const h = renderToStaticMarkup(<GateSummary gate={gateRounds([att("failed", { passed: false, state: "timed_out", tail: "" })])} />);
    expect(h).toContain("timed out");
    expect(h).not.toContain("did not finish");
  });
  it("names an error gate as an error", () => {
    const h = renderToStaticMarkup(<GateSummary gate={gateRounds([att("failed", { passed: false, state: "error", tail: "" })])} />);
    expect(h).toContain("Latest: error");
    expect(h).not.toContain("did not finish");
  });
  it("says did not run for not_run", () => {
    expect(renderToStaticMarkup(<GateSummary gate={gateRounds([att("failed", { passed: false, state: "not_run", tail: "" })])} />)).toContain("did not run");
  });
});
