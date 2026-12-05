import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { LimitBars } from "./LimitBars";
import type { BudgetStatus } from "../../lib/budget";

const NOW = 1_800_000_000;
const status = (resets_at: number): BudgetStatus => ({
  fleet_only: false, rules_version: 1,
  models: [{
    key: "codex", agent: "codex", tier: "scarce", state: "ok", limited_until: null, limit_scope: null, running: 0, max_concurrent: 1, today_tokens: 0, soft: null, hard: null,
    accounts: [{ account: "a", node: "n", label: "main", state: "ok", limited_until: null, limit_scope: null, running: 0,
      rate_limits: { primary: { used_percent: 85, resets_at, window_minutes: 300 }, secondary: null, seen_at: NOW - 1000 } }],
  }],
}) as unknown as BudgetStatus;
const render = (s: BudgetStatus) => renderToStaticMarkup(<LimitBars status={s} now={NOW} loading={false} />);

describe("LimitBars expired window (E6)", () => {
  it("says 'reset at' with no reading since, and no percentage", () => {
    const h = render(status(NOW - 60));
    expect(h).toContain("reset at");
    expect(h).toContain("no reading since");
    expect(h).not.toContain("85%");
    expect(h).not.toContain("resets in now");
  });
  it("shows the percentage while the window is open", () => {
    const h = render(status(NOW + 3600));
    expect(h).toContain("85% used");
    expect(h).not.toContain("no reading since");
  });
  it("treats resets_at equal to now as expired", () => {
    expect(render(status(NOW))).toContain("no reading since");
  });
});
