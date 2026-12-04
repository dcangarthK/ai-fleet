import { describe, expect, it } from "vitest";
import { tabCount, type Counts } from "./data";

const counts = (o: Partial<Counts> = {}): Counts => ({
  total: 400,
  by_state: { queued: 2, starting: 1, working: 3, awaiting_approval: 1, blocked: 2, review: 5, failed: 4, interrupted: 1, capped: 2, done: 370, cancelled: 9 },
  needs_you: 3,
  review: { finished: 2, ready: 2, merged_check: 1 },
  visible: { total: 390, by_state: { queued: 1, working: 2, review: 4, done: 365, failed: 3, cancelled: 9, interrupted: 1, capped: 2, blocked: 2, awaiting_approval: 1 }, review: { finished: 2, ready: 1, merged_check: 1 } },
  ...o,
});

describe("tabCount", () => {
  it("sums the states of a tab from the server's counts, not from loaded rows", () => {
    expect(tabCount(counts(), "active")).toBe(6);
  });
  it("counts the waiting tab as approvals plus blocked", () => {
    expect(tabCount(counts(), "waiting")).toBe(3);
  });
  it("counts problems across failed, interrupted and capped", () => {
    expect(tabCount(counts(), "problems")).toBe(7);
  });
  it("counts the finished tab as done plus cancelled", () => {
    expect(tabCount(counts(), "finished")).toBe(379);
  });
  it("uses the total for the all tab", () => {
    expect(tabCount(counts(), "all")).toBe(400);
  });
  it("counts the review tab from the review state", () => {
    expect(tabCount(counts(), "review")).toBe(5);
  });
  it("gives no number for a tab that depends on display tone", () => {
    expect(tabCount(counts(), "attention")).toBeUndefined();
  });
  it("gives no number before the counts have loaded", () => {
    expect(tabCount(undefined, "active")).toBeUndefined();
  });
  it("with show checks on, counts every task including hidden ones", () => {
    expect(tabCount(counts(), "all", true)).toBe(400);
    expect(tabCount(counts(), "finished", true)).toBe(379);
  });
  it("with show checks off, counts only the tasks the list shows", () => {
    expect(tabCount(counts(), "all", false)).toBe(390);
    expect(tabCount(counts(), "finished", false)).toBe(374);
  });
  it("with show checks off and no visible counts from the server, gives no number", () => {
    expect(tabCount(counts({ visible: undefined }), "all", false)).toBeUndefined();
  });
  it("treats a state the server did not report as zero", () => {
    expect(tabCount(counts({ by_state: { done: 1 } }), "active")).toBe(0);
  });
});
