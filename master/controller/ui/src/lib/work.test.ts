import { describe, expect, it } from "vitest";
import { citesIn, deriveChain, filterWork, gateRounds, gateText, findWorkRoot, normStage, parseFindings, parseVerdict, splitCitations, splitDiff, type DetailAttempt } from "./work";
import type { WorkItem } from "./lineage";

const att = (o: Partial<DetailAttempt>): DetailAttempt => ({
  id: "t", parent_id: null, title: null, state: "done", kind: null, stage: null, agent: "claude", model: null, account: null, account_label: null,
  node: null, branch: null, created_at: 1, ended_at: 2, gate: null, exit_code: 0, verdict: null, resolution: null, superseded_by: null, result_excerpt: "", tokens: null, ...o,
});

const item = {
  root_id: "r", title: "Hello", outcome: null, display: { tone: "running", label: "Working" }, updated_at: 1,
  attempts: [{ id: "a1", title: "t", agent: "codex", model: null, link: null, state: "working", display: { tone: "running", label: "Working" } }],
} as unknown as WorkItem;
const none = { q: "", model: "", account: "", kind: "", view: "all" };

describe("work", () => {
  it("normalises stages", () => { expect(normStage("Final_Review")).toBe("final"); });
  it("derives chain with planned stages after actual", () => {
    const c = deriveChain({ attempts: [att({ id: "a", stage: "build" })], chain: [{ stage: "build", agent: "x" }, { stage: "merge", agent: "y" }] });
    expect(c.map((s) => [s.name, s.status])).toEqual([["build", "done"], ["merge", "plan"]]);
  });
  it("marks failed gate", () => {
    const c = deriveChain({ attempts: [att({ stage: "build", gate: { passed: false, tail: "" } })], chain: null });
    expect(c.find((s) => s.name === "gate")?.detail).toBe("failed, 1 of 3");
  });
  it("gated build plus gateless review reads passed, round 1, never running", () => {
    const c = deriveChain({ attempts: [att({ id: "b", stage: "build", gate: { passed: true, tail: "" } }), att({ id: "r", stage: "review", state: "review", gate: null })], chain: null });
    expect(c.find((s) => s.name === "gate")?.detail).toBe("passed, round 1");
  });
  it("attempts without a real gate result show no gate stage and say No gate", () => {
    expect(gateRounds([att({ gate: null })]).rounds).toBe(0);
    expect(gateText(gateRounds([att({ gate: null })])).text).toBe("No gate");
    expect(deriveChain({ attempts: [att({ stage: "build" })], chain: null }).some((s) => s.name === "gate")).toBe(false);
  });
  it("not_run counts as a round, reads Gate did not run, bad tone", () => {
    const g = gateRounds([att({ gate: { passed: false, state: "not_run", tail: "" } })]);
    expect(g.rounds).toBe(1);
    expect(gateText(g)).toEqual({ text: "Gate did not run", tone: "bad" });
    const c = deriveChain({ attempts: [att({ stage: "build", gate: { passed: false, state: "not_run", tail: "" } })], chain: null });
    expect(c.find((s) => s.name === "gate")).toMatchObject({ detail: "did not run", status: "bad" });
  });
  it.each([["timed_out", "timed out"], ["error", "error"]])("%s gate reads %s in the chain, not plain failed", (state, text) => {
    const c = deriveChain({ attempts: [att({ stage: "build", gate: { passed: false, state, tail: "" } as never })], chain: null });
    expect(c.find((s) => s.name === "gate")).toMatchObject({ detail: text, status: "bad" });
  });
  it("a planned gate stage with zero rounds on finished work is not shown", () => {
    const plan = [{ stage: "build", agent: "x" }, { stage: "gate", agent: "x" }];
    expect(deriveChain({ attempts: [att({ stage: "build", state: "done" })], chain: plan }).some((s) => s.name === "gate")).toBe(false);
  });
  it("a planned gate stage stays while an attempt is still active", () => {
    const plan = [{ stage: "build", agent: "x" }, { stage: "gate", agent: "x" }];
    expect(deriveChain({ attempts: [att({ stage: "build", state: "working" })], chain: plan }).some((s) => s.name === "gate")).toBe(true);
  });
  it("a capped attempt is a bad stage", () => {
    const c = deriveChain({ attempts: [att({ stage: "build", state: "capped" })], chain: null });
    expect(c[0].status).toBe("bad");
  });
  it("parses findings and cites", () => {
    const f = parseFindings("HIGH: bad thing [L12]\n  more detail\nLOW: nit");
    expect(f).toHaveLength(2);
    expect(f[0]).toMatchObject({ severity: "HIGH", cites: [12] });
  });
  it("does not treat prose starting with a severity word as a finding", () => {
    expect(parseFindings("High level overview\nHigh-level summary\nLow risk change overall\n# High level")).toHaveLength(0);
    expect(parseFindings("**HIGH** bad\n[MED] other\nLOW - nit\nMEDIUM: x")).toHaveLength(4);
  });
  it("keeps a bare HIGH: heading with its indented detail", () => {
    const f = parseFindings("HIGH:\n  token leaks in log [L4]\n  second line");
    expect(f).toHaveLength(1);
    expect(f[0]).toMatchObject({ severity: "HIGH", title: "token leaks in log [L4] second line", cites: [4] });
  });
  it("parses verdict", () => { expect(parseVerdict("Verdict: approved")).toBe("approved"); expect(parseVerdict("none")).toBeNull(); });
  it("splits citations", () => {
    expect(splitCitations("see [L3].")).toEqual([{ kind: "text", text: "see " }, { kind: "cite", line: 3 }, { kind: "text", text: "." }]);
    expect(citesIn("[L2] [L2] [L1]")).toEqual([1, 2]);
  });
  it("splits diff", () => { expect(splitDiff("diff --git a/x b/x\n+a\n-b\n")[0]).toMatchObject({ path: "x", added: 1, removed: 1 }); });
  it("finds root by attempt id", () => {
    expect(findWorkRoot([item], "a1")).toBe("r");
    expect(findWorkRoot([item], "zz")).toBeNull();
  });
  it("filters", () => {
    expect(filterWork([item], { ...none, q: "hell" })).toHaveLength(1);
    expect(filterWork([item], { ...none, view: "codex" })).toHaveLength(1);
    expect(filterWork([item], { ...none, view: "merge" })).toHaveLength(0);
  });
});

import { diffAnchor, isCommitHash, whyAttempt } from "./work";
describe("task B helpers", () => {
  it("splits a diff into files with counts for the tree", () => {
    const f = splitDiff("diff --git a/x.ts b/x.ts\n--- a/x.ts\n+++ b/x.ts\n+a\n+b\n-c\ndiff --git a/y b/y\n+z\n");
    expect(f.map((x) => [x.path, x.added, x.removed])).toEqual([["x.ts", 2, 1], ["y", 1, 0]]);
  });
  it("makes safe anchors", () => { expect(diffAnchor("src/a b.ts")).toBe("diff-src-a-b-ts"); });
  it("validates commit hashes strictly", () => {
    expect(isCommitHash("abc1234")).toBe(true);
    expect(isCommitHash("ABCDEF0123456789abcdef0123456789abcdef01")).toBe(true);
    expect(isCommitHash("abc123")).toBe(false);
    expect(isCommitHash("xyz1234")).toBe(false);
    expect(isCommitHash("a".repeat(41))).toBe(false);
  });
  it("explains routing", () => {
    const w = whyAttempt(att({ model: "sonnet", account_label: "spare", kind: "fix", stage: "fix" }));
    expect(w).toMatchObject({ model: "sonnet", account: "spare", kind: "fix" });
    expect(w.rule).toMatch(/builder/);
  });
});

// docs/SPEC-dashboard-fixes-2.md E7: /api/work sends one entry per RUN; only a task's current run can need the owner.
import { groupOf, needsOwnerCount, workSummary } from "./work";
describe("needs-you counts current runs only", () => {
  const run = (id: string, state: string, current?: boolean) => ({
    id, title: "t", agent: "claude", model: null, link: null, state, display: { tone: "attention", label: "x" }, failure_reason: null,
    started_at: null, ended_at: null, resolution: null, superseded_by: null, ...(current === undefined ? {} : { current }),
  });
  const item = (root: string, attempts: ReturnType<typeof run>[], tone = "ok"): WorkItem =>
    ({ root_id: root, title: root, outcome: null, display: { tone, label: "x" }, updated_at: 1, attempts }) as unknown as WorkItem;

  it("earlier blocked runs of a task now in review add nothing and do not put it in needs", () => {
    const w = item("r", [run("t-1", "blocked", false), run("t-1", "blocked", false), run("t-1", "review", true)], "ok");
    expect(needsOwnerCount([w])).toBe(0);
    expect(groupOf(w)).not.toBe("needs");
    expect(workSummary([w], 0)).toContain("0 need you");
  });
  it("a task whose current run is blocked counts exactly once, however many earlier runs it has", () => {
    const w = item("r", [run("t-1", "blocked", false), run("t-1", "awaiting_approval", false), run("t-1", "blocked", false), run("t-1", "blocked", true)]);
    expect(needsOwnerCount([w])).toBe(1);
    expect(groupOf(w)).toBe("needs");
  });
  it("an entry without `current` still counts", () => {
    expect(needsOwnerCount([item("r", [run("t-1", "blocked")])])).toBe(1);
  });
  it("summary uses the server's need-you count when it is given and equal", () => {
    const w = item("r", [run("t-1", "blocked")]);
    expect(workSummary([w], 1)).toContain("1 need you,");
    expect(workSummary([w], 1)).not.toContain("in the items shown");
  });
  it("summary names the loaded count in brackets when the server count differs", () => {
    const w = item("r", [run("t-1", "blocked")]);
    expect(workSummary([w], 3)).toContain("3 need you (1 in the items shown)");
  });
  it("summary leaves the need-you figure out while counts have no data", () => {
    const w = item("r", [run("t-1", "blocked")]);
    const s = workSummary([w]);
    expect(s).not.toContain("need you");
    expect(s).toContain("1 work item.");
    expect(s).toContain("0 to check");
  });
});
