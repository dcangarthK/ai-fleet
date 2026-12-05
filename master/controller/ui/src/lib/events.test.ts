import { describe, expect, it } from "vitest";
import type { FleetEvent } from "./api";
import { EVENTS_URL, newestFirst } from "./data";
import { collapseEvents, describeEvent } from "./events";

const ev = (id: number): FleetEvent => ({ id, ts: id, task_id: null, type: "t", data: null });

describe("event sentences", () => {
  it.each([
    ["service.alert", { node: "m1", service: "ollama", reason: "down" }, /ollama/],
    ["service.heal", { node: "m1", service: "ollama" }, /ollama/],
    ["node.disk_low", { node: "m1", state: "started" }, /disk/i],
    ["budget.rules_invalid", { error: "bad json" }, /rules/i],
    ["budget.limit_reset", { account: "spare" }, /spare/],
  ])("%s reads as a sentence", (type, data, re) => {
    const text = describeEvent(type, data);
    expect(text).toMatch(re);
    expect(text).not.toBe(type);
  });
  it("unknown types read as words", () => {
    expect(describeEvent("foo.bar_baz", { node: "n1" })).toBe("Foo bar baz (n1)");
    expect(describeEvent("foo.bar_baz", null)).toBe("Foo bar baz");
  });
  it("still describes known task events", () => {
    expect(describeEvent("task.failed", { title: "X" })).toBe("“X” failed");
  });
});

describe("collapseEvents", () => {
  const e = (id: number, type: string, task_id: string | null = null): FleetEvent => ({ id, ts: id, task_id, type, data: null });
  it("collapses five identical consecutive rows into one with a count", () => {
    const rows = collapseEvents([1, 2, 3, 4, 5].map((i) => e(i, "service.alert")));
    expect(rows).toHaveLength(1);
    expect(rows[0].count).toBe(5);
    expect(rows[0].event.id).toBe(1);
  });
  it("keeps different types and subjects apart", () => {
    const rows = collapseEvents([e(4, "a"), e(3, "a", "t-1"), e(2, "b"), e(1, "a")]);
    // With no group given only neighbours fold, so rows separated by another row stay apart.
    expect(rows.map((r) => r.count)).toEqual([1, 1, 1, 1]);
  });
  it("without a group folds only consecutive rows", () => {
    expect(collapseEvents([e(3, "a"), e(2, "a"), e(1, "b")]).map((r) => r.count)).toEqual([2, 1]);
  });
  it("keeps the two state transitions of one subject apart", () => {
    const d = (id: number, state: string): FleetEvent => ({ id, ts: id, task_id: null, type: "node.disk_low", data: { node: "a", state } });
    const rows = collapseEvents([d(4, "cleared"), d(3, "low"), d(2, "cleared"), d(1, "low")], () => "g");
    expect(rows.map((r) => [r.event.id, r.count])).toEqual([[4, 2], [3, 2]]);
  });
  it("keeps different task states of one task apart (type differs)", () => {
    const t = (id: number, type: string): FleetEvent => ({ id, ts: id, task_id: "t-1", type, data: { title: "X" } });
    expect(collapseEvents([t(3, "task.working"), t(2, "task.blocked"), t(1, "task.working")], () => "g").map((r) => r.count)).toEqual([2, 1]);
  });
  it("folds interleaved repeats from three nodes within one group, keeping the newest", () => {
    const n = (id: number, node: string): FleetEvent => ({ id, ts: id, task_id: null, type: "service.alert", data: { node, service: "ollama" } });
    const rows = collapseEvents([n(9, "a"), n(8, "b"), n(7, "c"), n(6, "a"), n(5, "b"), n(4, "c")], () => "g");
    expect(rows.map((r) => [r.event.id, r.count])).toEqual([[9, 2], [8, 2], [7, 2]]);
  });
  it("does not fold across time groups", () => {
    const n = (id: number): FleetEvent => ({ id, ts: id, task_id: null, type: "service.alert", data: { node: "a" } });
    const rows = collapseEvents([n(9), n(8), n(2), n(1)], (ev) => (ev.ts > 5 ? "recent" : "earlier"));
    expect(rows.map((r) => [r.event.id, r.count])).toEqual([[9, 2], [2, 2]]);
  });
  it("keeps different types apart within a group", () => {
    expect(collapseEvents([e(3, "a"), e(2, "b"), e(1, "a")], () => "g").map((r) => r.count)).toEqual([2, 1]);
  });
});

describe("events feed", () => {
  it("asks for the newest events, without after", () => {
    expect(EVENTS_URL).toContain("/api/events/list");
    expect(EVENTS_URL).not.toContain("after");
    expect(EVENTS_URL).toContain("limit=1000");
  });
  it("orders newest first whatever order the server used", () => {
    expect(newestFirst([ev(3), ev(2), ev(1)]).map((e) => e.id)).toEqual([3, 2, 1]);
    expect(newestFirst([ev(1), ev(2), ev(3)]).map((e) => e.id)).toEqual([3, 2, 1]);
    expect(newestFirst(undefined)).toEqual([]);
  });
  it("does not mutate its input", () => {
    const input = [ev(1), ev(2)];
    newestFirst(input);
    expect(input.map((e) => e.id)).toEqual([1, 2]);
  });
});
