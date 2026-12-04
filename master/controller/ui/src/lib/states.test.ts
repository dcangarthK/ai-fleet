import { describe, expect, it } from "vitest";
import { STATE } from "./format";
import { ACTIVE, FAILURE, RESUMABLE, SETTLED } from "./states";

describe("state sets", () => {
  it("ACTIVE and SETTLED together are exactly the keys of STATE", () => {
    expect([...ACTIVE, ...SETTLED].sort()).toEqual(Object.keys(STATE).sort());
  });
  it("ACTIVE and SETTLED do not overlap", () => {
    expect([...ACTIVE].filter((s) => SETTLED.has(s))).toEqual([]);
  });
  it("capped is settled, resumable and a failure", () => {
    expect(SETTLED.has("capped")).toBe(true);
    expect(RESUMABLE.has("capped")).toBe(true);
    expect(FAILURE.has("capped")).toBe(true);
  });
  it("FAILURE holds failed and interrupted too", () => {
    expect([...FAILURE].sort()).toEqual(["capped", "failed", "interrupted"]);
  });
});
