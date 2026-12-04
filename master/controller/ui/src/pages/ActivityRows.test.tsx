import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { ActivityRows } from "./Misc";
import type { FleetEvent } from "../lib/api";

const ev = (id: number): FleetEvent => ({ id, ts: 1700000000 + id, task_id: null, type: "service.alert", data: { node: "m1", service: "ollama", reason: "down" } });
const render = (rows: FleetEvent[]) => renderToStaticMarkup(<MemoryRouter><table><ActivityRows all={rows} rows={rows} /></table></MemoryRouter>);

describe("Activity rows", () => {
  it("renders a collapsed run once, with x3, using the event sentence", () => {
    const h = render([ev(3), ev(2), ev(1)]);
    expect(h).toContain("×3");
    expect(h.match(/needs attention/g)).toHaveLength(1);
    expect(h).toContain("ollama");
  });
  it("shows no count on a single row", () => {
    expect(render([ev(1)])).not.toContain("×");
  });
});
