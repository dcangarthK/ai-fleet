// Dashboard fixes round 2 (docs/SPEC-dashboard-fixes-2.md): E2 default attempt, E7 one meaning of "need you".
import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import { attemptNeedsOwner, defaultAttemptId, deriveChain, detailPollMs, detailRedirect, groupCount, groupHeading, groupOf, hashSelection, needsGroups, refreshNotice, retryDetail, needsOwnerCount, VIEWS, workSummary, type DetailAttempt } from "./work";
import type { WorkItem } from "./lineage";

const att = (o: Partial<DetailAttempt>): DetailAttempt => ({
  id: "t", parent_id: null, title: null, state: "done", kind: null, stage: null, agent: "claude", model: null, account: null, account_label: null,
  node: null, branch: null, created_at: 1, ended_at: 2, gate: null, exit_code: 0, verdict: null, resolution: null, superseded_by: null, result_excerpt: "", tokens: null, ...o,
});

describe("defaultAttemptId (E2)", () => {
  const capped = att({ id: "t-capped", state: "capped" });
  const cancelled = att({ id: "t-cancelled", state: "cancelled" });
  it("ignores a log-line hash (L12) so a click on a log line cannot move the selection", () => {
    expect(defaultAttemptId([capped, cancelled], "#L12")).toBe("t-capped");
  });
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

describe("hashSelection (a link to another attempt on the same page)", () => {
  const list = [att({ id: "t-a" }), att({ id: "t-b" })];
  it("selects the attempt a new hash names", () => {
    expect(hashSelection(list, "#t-b", null)).toBe("t-b");
  });
  it("does nothing for a hash already applied, so a hand pick stays", () => {
    expect(hashSelection(list, "#t-b", "#t-b")).toBeNull();
  });
  it("selects again when the hash changes to another attempt after a hand pick", () => {
    expect(hashSelection(list, "#t-a", "#t-b")).toBe("t-a");
  });
  it("leaves the selection alone for a hash that names no attempt (log lines)", () => {
    expect(hashSelection(list, "#L12", "#t-b")).toBeNull();
    expect(hashSelection(list, "", null)).toBeNull();
  });
  it("waits while the attempts have not loaded", () => {
    expect(hashSelection([], "#t-b", null)).toBeNull();
  });
});

describe("refresh failure notice", () => {
  it("a 4xx will not retry and offers a reload", () => {
    const n = refreshNotice(new ApiError(404, "gone"));
    expect(n.retries).toBe(false);
    expect(n.text).toContain("will not retry");
    expect(n.text).toContain("Reload");
    expect(n.text).not.toContain("try again");
  });
  it("other errors say it will try again", () => {
    for (const e of [new ApiError(500, "x"), new TypeError("Failed to fetch")]) {
      const n = refreshNotice(e);
      expect(n.retries).toBe(true);
      expect(n.text).toContain("try again");
      expect(n.text).not.toContain("will not retry");
    }
  });
  it("agrees with the polling rule", () => {
    for (const e of [new ApiError(403, "x"), new ApiError(500, "x"), new Error("n")]) {
      expect(refreshNotice(e).retries).toBe(detailPollMs(e, []) !== false);
    }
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
  it("keeps polling after a failed refetch, and stops only for a 4xx", () => {
    const running = [{ state: "working" }];
    expect(detailPollMs(new ApiError(500, "x"), running)).toBe(5000);
    expect(detailPollMs(new TypeError("Failed to fetch"), [])).toBe(30_000);
    expect(detailPollMs(null, running)).toBe(5000);
    expect(detailPollMs(new ApiError(404, "gone"), running)).toBe(false);
    expect(detailPollMs(new ApiError(403, "no"), [])).toBe(false);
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
  const wi = (root: string, states: string[], tone = "attention", extra: Record<string, unknown> = {}): WorkItem => ({
    root_id: root, title: root, outcome: null, display: { tone, label: "x" }, updated_at: 1,
    attempts: states.map((s, i) => ({ id: `${root}-${i}`, title: "t", agent: "claude", model: null, link: null, state: s, display: { tone, label: "x" }, failure_reason: null, started_at: null, ended_at: null, resolution: null, superseded_by: null, ...extra })),
  }) as unknown as WorkItem;
  it("a capped attempt with a resolution does not need the owner, whatever its tone", () => {
    expect(groupOf(wi("r", ["capped"], "attention", { resolution: { kind: "accepted_partial" } }))).toBe("check");
    expect(needsOwnerCount([wi("r", ["capped"], "attention", { resolution: { kind: "dismissed" } })])).toBe(0);
  });
  it("a superseded capped attempt does not need the owner", () => {
    expect(needsOwnerCount([wi("s", ["capped"], "attention", { superseded_by: "t-2" })])).toBe(0);
  });
  it("a capped attempt with an attention tone and no decision needs the owner", () => {
    expect(needsOwnerCount([wi("c", ["capped"])])).toBe(1);
  });
  it("a capped attempt with no decision needs the owner even when its tone is not attention", () => {
    expect(groupOf(wi("c", ["capped"], "resolved"))).toBe("needs");
  });
  it("a capped attempt with a paused tone and no decision still counts", () => {
    expect(needsOwnerCount([wi("p", ["capped"], "paused")])).toBe(1);
    expect(groupOf(wi("p", ["capped"], "paused"))).toBe("needs");
  });
  it("the Need you heading counts tasks (as the summary does); other groups count items", () => {
    expect(groupCount("needs", [wi("b", ["capped", "blocked"])])).toBe(2);
    expect(groupCount("check", [wi("c", ["failed"]), wi("e", ["failed"])])).toBe(2);
  });
  it("the heading names its unit, so it cannot read as a count of work items", () => {
    expect(groupHeading("needs", [wi("b", ["capped", "blocked"])])).toBe("Need you: 2 tasks");
    expect(groupHeading("needs", [wi("a", ["blocked"])])).toBe("Need you: 1 task");
    expect(groupHeading("check", [wi("c", ["failed"]), wi("e", ["failed"])])).toBe("To check (2)");
  });
  it("the first rendered group of the Needs me view announces, even when it is To check", () => {
    const onlyCheck = needsGroups([wi("c", ["failed"])]);
    expect(onlyCheck.map((g) => [g.id, g.quiet])).toEqual([["check", false]]);
    const both = needsGroups([wi("a", ["blocked"]), wi("c", ["failed"])]);
    expect(both.map((g) => [g.id, g.quiet])).toEqual([["needs", false], ["check", true]]);
    expect(needsGroups([])).toEqual([]);
  });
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
