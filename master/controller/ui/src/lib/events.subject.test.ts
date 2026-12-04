import { describe, expect, it } from "vitest";
import type { FleetEvent } from "./api";
import { collapseEvents, describeEvent } from "./events";

const e = (id: number, data: Record<string, unknown>): FleetEvent => ({ id, ts: id, task_id: null, type: "budget.limit", data });

describe("collapseEvents subjects", () => {
  it("keeps events for different accounts apart", () => {
    expect(collapseEvents([e(2, { account: "a" }), e(1, { account: "b" })]).map((r) => r.count)).toEqual([1, 1]);
  });
  it("keeps events for different models apart", () => {
    expect(collapseEvents([e(2, { model: "x" }), e(1, { model: "y" })]).map((r) => r.count)).toEqual([1, 1]);
  });
  it("keeps different keys apart and collapses equal full subjects", () => {
    expect(collapseEvents([e(3, { key: "k1" }), e(2, { key: "k2" })])).toHaveLength(2);
    expect(collapseEvents([e(3, { account: "a", model: "x" }), e(2, { account: "a", model: "x" })])[0].count).toBe(2);
    expect(collapseEvents([e(3, { account: "a", model: "x" }), e(2, { account: "a", model: "y" })])).toHaveLength(2);
  });
});

describe("describeEvent type lookup", () => {
  it("does not treat Object.prototype names as known types", () => {
    expect(describeEvent("constructor", null)).toBe("Constructor");
    expect(describeEvent("toString", null)).toBe("ToString");
  });
});
