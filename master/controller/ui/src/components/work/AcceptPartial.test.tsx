import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { PartialForm } from "./AcceptPartial";
import { REASON_MAX } from "../../lib/complete";

describe("Accept as partial form", () => {
  const html = (over: Partial<Parameters<typeof PartialForm>[0]> = {}) =>
    renderToStaticMarkup(<PartialForm reason="" error={null} busy={false} onReason={() => {}} onSubmit={() => {}} {...over} />);
  it("has a labelled reason field limited to 300 characters and an Accept as partial button", () => {
    const h = html();
    expect(h).toContain("Why is this good enough?");
    expect(h).toContain(`maxLength="${REASON_MAX}"`);
    expect(REASON_MAX).toBe(300);
    expect(h).toContain("Accept as partial");
  });
  it("shows the error and disables the button while busy", () => {
    expect(html({ error: "Say why." })).toContain("Say why.");
    expect(html({ busy: true })).toMatch(/<button[^>]*disabled/);
  });
});
