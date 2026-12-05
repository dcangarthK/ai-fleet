import { describe, expect, it } from "vitest";
import type { Assignment, FleetNode } from "./api";
import { gatewayDown, routing } from "./roles";

const asg = (o: Partial<Assignment>): Assignment => ({ role: "coder", node_id: "n1", model: "m", state: "active", routed: false, route_reason: null, ...o }) as Assignment;
// The controller's real text: no host:port in it.
const real = "sync failed: ConnectError: [Errno 61] Connection refused";
const withHost = `${real} at 127.0.0.1:4000`;

describe("gatewayDown (E5)", () => {
  it("reads well with the real reason text, which has no host:port", () => {
    const g = gatewayDown([asg({ route_reason: real }), asg({ role: "fast", route_reason: real })]);
    expect(g?.host).toBeNull();
    expect(g?.text).toBe("Model gateway unreachable; roles are not routed");
  });
  it("names host:port when the reason carries one", () => {
    const g = gatewayDown([asg({ route_reason: withHost })]);
    expect(g?.text).toBe("Model gateway unreachable at 127.0.0.1:4000; roles are not routed");
  });
  it("gives no banner when the reasons differ", () => {
    expect(gatewayDown([asg({ route_reason: real }), asg({ route_reason: "sync failed: other" })])).toBeNull();
  });
  it("gives no banner when any assignment is routed", () => {
    expect(gatewayDown([asg({ route_reason: real }), asg({ routed: true })])).toBeNull();
  });
  it("gives no banner for no assignments or an unrelated reason", () => {
    expect(gatewayDown([])).toBeNull();
    expect(gatewayDown([asg({ route_reason: "No deployment exists in the gateway." })])).toBeNull();
  });
});

describe("Roles rows (E5)", () => {
  const node = { healthy: true, models: ["m"] } as unknown as FleetNode;
  it("shows 'Not routed' with no raw error text when the banner explains it", () => {
    const r = routing(asg({ route_reason: real }), node, null, true);
    expect(r.label).toBe("Not routed");
    expect(r.why).toBe("");
  });
  it("shows the row's own reason when there is no banner", () => {
    const r = routing(asg({ route_reason: "No deployment exists in the gateway." }), node, null, false);
    expect(r.label).toBe("Not routed");
    expect(r.why).toBe("No deployment exists in the gateway.");
  });
});
