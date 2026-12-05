import { describe, expect, it } from "vitest";
import type { Assignment } from "./api";
import { gatewayDown, isSyncFailure } from "./roles";

const asg = (o: Partial<Assignment>): Assignment => ({ role: "coder", node_id: "n1", model: "m", state: "active", routed: false, route_reason: null, ...o }) as Assignment;
const reason = "sync failed: ConnectError: [Errno 61] Connection refused at 127.0.0.1:4000";

describe("gatewayDown (E5)", () => {
  it("gives one banner naming host:port when every assignment fails the same way", () => {
    const g = gatewayDown([asg({ route_reason: reason }), asg({ role: "fast", route_reason: reason })]);
    expect(g?.text).toBe("Model gateway unreachable at 127.0.0.1:4000; roles are not routed");
  });
  it("omits 'at ...' when the reason has no host:port", () => {
    expect(gatewayDown([asg({ route_reason: "sync failed: boom" })])?.text).toBe("Model gateway unreachable; roles are not routed");
  });
  it("gives no banner when the reasons differ", () => {
    expect(gatewayDown([asg({ route_reason: reason }), asg({ route_reason: "sync failed: other" })])).toBeNull();
  });
  it("gives no banner when any assignment is routed", () => {
    expect(gatewayDown([asg({ route_reason: reason }), asg({ routed: true })])).toBeNull();
  });
  it("gives no banner for no assignments or an unrelated reason", () => {
    expect(gatewayDown([])).toBeNull();
    expect(gatewayDown([asg({ route_reason: "No deployment exists in the gateway." })])).toBeNull();
  });
  it("recognises a sync failure reason", () => {
    expect(isSyncFailure(reason)).toBe(true);
    expect(isSyncFailure("other")).toBe(false);
  });
});
