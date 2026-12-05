// Roles page logic (docs/SPEC-dashboard-fixes-2.md E5). Pure, so it is testable without rendering.
import type { Assignment, FleetNode } from "./api";
import { explainReason } from "./format";

const SYNC_FAILED = /^sync failed:/i;
const HOST_PORT = /\b((?:\d{1,3}(?:\.\d{1,3}){3}|[A-Za-z][\w-]*(?:\.[\w-]+)*):\d{2,5})\b/;

/**
 * When every assignment is unrouted for the same "sync failed: ..." reason, the gateway is down once, not once per row.
 * Returns the banner text, or null when the reasons differ, any assignment is routed, or there are none.
 * `host` is the host:port found in the reason text; null when the text has none.
 */
export function gatewayDown(assignments: Assignment[]): { host: string | null; text: string } | null {
  if (assignments.length === 0) return null;
  const reasons = assignments.map((a) => (a.routed == null || a.routed ? null : a.route_reason ?? null));
  const first = reasons[0];
  if (!first || !SYNC_FAILED.test(first) || reasons.some((r) => r !== first)) return null;
  const host = HOST_PORT.exec(first)?.[1] ?? null;
  return { host, text: `Model gateway unreachable${host ? ` at ${host}` : ""}; roles are not routed` };
}

/** The status of one assignment row. With `gatewayBanner` set, a "Not routed" row carries no raw error text. */
export function routing(a: Assignment, n: FleetNode | undefined, reason: string | null | undefined, gatewayBanner = false) {
  if (a.state === "pending_install") return { tone: "accent", label: "Waiting for install", why: "Switches on when the model is installed and tested." };
  if (a.state === "blocked" || a.state === "failed") return { tone: a.state === "blocked" ? "warn" : "bad", label: a.state === "blocked" ? "Install blocked" : "Install failed", why: explainReason(reason) };
  // SQLite stores routed as 0/1; treat any non-null value as the gateway's answer.
  const routed = a.routed == null ? null : Boolean(a.routed);
  if (routed === true) return { tone: "ok", label: "Live", why: "" };
  // One banner explains a gateway that is down for every row, so the rows carry no raw error text (spec E5).
  if (routed === false) return { tone: "bad", label: "Not routed", why: gatewayBanner ? "" : a.route_reason ?? "No deployment exists in the gateway." };
  // Older controllers don't report routing; fall back to node health.
  const live = !!n?.healthy && n.models.includes(a.model);
  if (live) return { tone: "ok", label: "Probably live", why: "The gateway didn't report routing; the node and model are up." };
  return { tone: "bad", label: "Not routed", why: !n ? "The node is gone." : !n.healthy ? "The node's model server isn't answering." : "The model is no longer on the node." };
}
