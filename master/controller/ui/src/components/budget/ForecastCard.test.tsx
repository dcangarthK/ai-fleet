import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { ForecastCard } from "./ForecastCard";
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
const render = (s: BudgetStatus) => renderToStaticMarkup(<ForecastCard status={s} now={NOW} />);

describe("ForecastCard expired window (E6)", () => {
  it("offers no forecast once resets_at has passed", () => {
    const h = render(status(NOW - 60));
    expect(h).toContain("Nothing to forecast");
    expect(h).not.toContain("forecast-sentence");
    expect(h).not.toContain("85%");
  });
  it("forecasts while the window is open (so the skip above is not vacuous)", () => {
    const h = render(status(NOW + 3600));
    expect(h).toContain("forecast-sentence");
    expect(h).toContain("Now 85%");
  });
  it("treats resets_at equal to now as expired", () => {
    expect(render(status(NOW))).toContain("Nothing to forecast");
  });
});
