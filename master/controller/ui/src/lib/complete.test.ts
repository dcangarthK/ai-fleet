import { describe, expect, it } from "vitest";
import { acceptPartialBody, completeControl, REASON_MAX } from "./complete";

describe("completeControl", () => {
  it("plain Complete on review", () => {
    expect(completeControl("review")).toEqual({ label: "Complete", disabled: false, needsReason: false });
  });
  it.each(["capped", "failed", "blocked", "interrupted"])("asks for a reason on %s", (s) => {
    expect(completeControl(s)).toEqual({ label: "Accept as partial", disabled: false, needsReason: true });
  });
  it.each(["done", "cancelled", "working", "queued"])("is disabled on %s", (s) => {
    expect(completeControl(s).disabled).toBe(true);
  });
});

describe("acceptPartialBody", () => {
  it("posts accept_partial with the trimmed reason", () => {
    expect(acceptPartialBody("  good enough ")).toEqual({ body: { accept_partial: true, reason: "good enough" } });
  });
  it("refuses an empty reason", () => {
    expect(acceptPartialBody("   ")).toHaveProperty("error");
  });
  it("accepts 300 characters and refuses 301", () => {
    expect(acceptPartialBody("x".repeat(REASON_MAX))).toHaveProperty("body");
    expect(acceptPartialBody("x".repeat(REASON_MAX + 1))).toHaveProperty("error");
  });
});
