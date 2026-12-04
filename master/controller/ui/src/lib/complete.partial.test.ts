import { describe, expect, it, vi } from "vitest";
import { submitPartial } from "./complete";

const deps = (ok: boolean) => ({ confirm: vi.fn(async () => ok), post: vi.fn(async () => ({})) });

describe("submitPartial", () => {
  it("refuses an empty reason without asking or posting", async () => {
    const d = deps(true);
    expect(await submitPartial("t-1", "  ", d)).toMatchObject({ ok: false, error: expect.any(String) });
    expect(d.confirm).not.toHaveBeenCalled();
    expect(d.post).not.toHaveBeenCalled();
  });
  it("refuses a reason over 300 characters", async () => {
    const d = deps(true);
    expect(await submitPartial("t-1", "x".repeat(301), d)).toMatchObject({ ok: false });
    expect(d.post).not.toHaveBeenCalled();
  });
  it("asks first and posts nothing when the person says no", async () => {
    const d = deps(false);
    expect(await submitPartial("t-1", "good enough", d)).toEqual({ ok: false });
    expect(d.confirm).toHaveBeenCalledTimes(1);
    expect(d.post).not.toHaveBeenCalled();
  });
  it("posts {accept_partial: true, reason} to /complete after confirmation", async () => {
    const d = deps(true);
    expect(await submitPartial("t-1", " good enough ", d)).toEqual({ ok: true });
    expect(d.post).toHaveBeenCalledWith("/api/tasks/t-1/complete", { accept_partial: true, reason: "good enough" });
  });
});
