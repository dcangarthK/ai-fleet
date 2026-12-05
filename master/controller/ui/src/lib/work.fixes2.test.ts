// Dashboard fixes round 2 (docs/SPEC-dashboard-fixes-2.md): E2 default attempt, E7 one meaning of "need you".
import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import { attemptNeedsOwner, defaultAttemptId, deriveChain, detailRedirect, groupOf, retryDetail, needsOwnerCount, VIEWS, workSummary, type DetailAttempt } from "./work";
import type { WorkItem } from "./lineage";

const att = (o: Partial<DetailAttempt>): DetailAttempt => ({
  id: "t", parent_id: null, title: null, state: "done", kind: null, stage: null, agent: "claude", model: null, account: null, account_label: null,
  node: null, branch: null, created_at: 1, ended_at: 2, gate: null, exit_code: 0, verdict: null, resolution: null, result_excerpt: "", tokens: null, ...o,
});

describe("defaultAttemptId (E2)", () => {
  const capped = att({ id: "t-capped", state: "capped" });
  const cancelled = att({ id: "t-cancelled", state: "cancelled" });
  it("prefers the attempt named in the URL hash", () => {
    expect(defaultAttemptId([capped, cancelled], "#t-cancelled")).toBe("t-cancelled");
  });
  it("ignores a hash that names no attempt", () => {
    expect(defaultAttemptId([capped, cancelled], "#nope")).toBe("t-capped");
  });
  it("picks the capped attempt over a newer cancelled one", () => {
    expect(defaultAttemptId([capped, cancelled], "")).toBe("t-capped");
  });
  it("picks the newest of several owner-needing attempts", () => {
    expect(defaultAttemptId([att({ id: "t-blocked", state: "blocked" }), capped, cancelled], "")).toBe("t-capped");
  });
  it("skips a capped attempt that is resolved or superseded", () => {
    const resolved = att({ id: "t-res", state: "capped", resolution: { kind: "dismissed" } });
    const sup = att({ id: "t-sup", state: "capped", superseded_by: "t-x" });
    expect(defaultAttemptId([resolved, sup, cancelled], "")).toBe("t-cancelled");
  });
  it("falls back to the newest attempt", () => {
    expect(defaultAttemptId([att({ id: "a" }), att({ id: "b" })], "")).toBe("b");
  });
  it("returns undefined for no attempts", () => {
    expect(defaultAttemptId([], "")).toBeUndefined();
  });
  it("the chain chip shows the owner-needing attempt's state", () => {
    const chain = deriveChain({ attempts: [att({ id: "t-capped", state: "capped", stage: "build" }), att({ id: "t-cancelled", state: "cancelled", stage: "build" })], chain: null });
    expect(chain[0].taskId).toBe("t-capped");
    expect(chain[0].detail).toContain("capped");
  });
});

describe("work detail load errors (E1)", () => {
  const child = new ApiError(404, "not a root", { detail: "not a root", root_id: "t-root" });
  it("redirects a 404 that carries root_id to the root with the task id in the hash", () => {
    expect(detailRedirect(child, "t-child")).toBe("/work/t-root#t-child");
  });
  it("does not redirect an unknown id (plain 404)", () => {
    expect(detailRedirect(new ApiError(404, "nope", { detail: "nope" }), "t-x")).toBeNull();
  });
  it("does not redirect other errors", () => {
    expect(detailRedirect(new ApiError(500, "boom", { root_id: "t-root" }), "t-x")).toBeNull();
    expect(detailRedirect(new Error("network"), "t-x")).toBeNull();
  });
  it("never retries a 4xx, so the error state shows at once", () => {
    expect(retryDetail(0, new ApiError(404, "nope"))).toBe(false);
  });
  it("retries a server or network failure once", () => {
    expect(retryDetail(0, new ApiError(500, "x"))).toBe(true);
    expect(retryDetail(1, new ApiError(500, "x"))).toBe(false);
    expect(retryDetail(0, new TypeError("Failed to fetch"))).toBe(true);
  });
});

describe("needs-you rule (E7)", () => {
  it("matches the server rule for each state", () => {
    expect(attemptNeedsOwner({ state: "awaiting_approval" })).toBe(true);
    expect(attemptNeedsOwner({ state: "blocked" })).toBe(true);
    expect(attemptNeedsOwner({ state: "capped", resolution: null })).toBe(true);
    expect(attemptNeedsOwner({ state: "capped", resolution: { kind: "accepted_partial" } })).toBe(false);
    expect(attemptNeedsOwner({ state: "capped", superseded_by: "t-2" })).toBe(false);
    expect(attemptNeedsOwner({ state: "failed" })).toBe(false);
  });
  const wi = (root: string, states: string[], tone = "attention"): WorkItem => ({
    root_id: root, title: root, outcome: null, display: { tone, label: "x" }, updated_at: 1,
    attempts: states.map((s, i) => ({ id: `${root}-${i}`, title: "t", agent: "claude", model: null, link: null, state: s, display: { tone, label: "x" }, failure_reason: null, started_at: null, ended_at: null })),
  }) as unknown as WorkItem;
  const items = [wi("a", ["blocked"]), wi("b", ["capped", "blocked"]), wi("c", ["failed"]), wi("d", ["done"], "ok")];
  it("counts attempts that need the owner, like /api/counts", () => {
    expect(needsOwnerCount(items)).toBe(3);
  });
  it("summary reads N need you, M to check", () => {
    const s = workSummary(items);
    expect(s).toContain("3 need you");
    expect(s).toContain("1 to check");
  });
  it("a failed attention item is to check, not need you", () => {
    expect(groupOf(wi("c", ["failed"]))).toBe("check");
    expect(groupOf(wi("a", ["blocked"]))).toBe("needs");
  });
  it("the Needs me view keeps both groups", () => {
    const view = VIEWS.find((v) => v.id === "needs")!;
    expect(items.filter(view.test).map((i) => i.root_id)).toEqual(["a", "b", "c"]);
  });
});
