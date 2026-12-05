// Roles page logic (docs/SPEC-dashboard-fixes-2.md E5). Pure, so it is testable without rendering.
import type { Assignment } from "./api";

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

/** True for a row whose reason the banner already explains, so the row shows only "Not routed". */
export const isSyncFailure = (reason: string | null | undefined): boolean => !!reason && SYNC_FAILED.test(reason);
