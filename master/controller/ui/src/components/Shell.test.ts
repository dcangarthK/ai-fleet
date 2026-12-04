import { describe, expect, it } from "vitest";
import { waitingCount } from "./Shell";

const task = (state: string, resolution: unknown = null, superseded_by: string | null = null) => ({ state, resolution, superseded_by }) as never;

describe("needs-you badge", () => {
  const rows = [task("awaiting_approval"), task("blocked"), task("capped", { kind: "dismissed" }), task("done"), task("capped", null, "t-9")];
  it("falls back to the local filter when the counts request errors", () => {
    expect(waitingCount(true, 7, rows)).toBe(2);
  });
  it("uses the server count when it is there", () => {
    expect(waitingCount(false, 7, rows)).toBe(7);
  });
  it("falls back when counts has no number yet", () => {
    expect(waitingCount(false, undefined, rows)).toBe(2);
  });
});
