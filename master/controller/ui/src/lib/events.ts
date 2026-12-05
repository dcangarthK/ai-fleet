// Activity feed text (dashboard spec D8): a sentence for every event type, never only a raw type.
import type { FleetEvent } from "./api";
import { extraEventText } from "./decisions";

const str = (v: unknown, fallback: string): string => (typeof v === "string" && v ? v : fallback);

/** "foo.bar_baz" -> "Foo bar baz". */
export function typeWords(type: string): string {
  const words = type.replace(/[._]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Event";
}

function subject(d: Record<string, unknown>): string {
  const s = d.node ?? d.service ?? d.account ?? d.model ?? d.key;
  return typeof s === "string" && s ? ` (${s})` : "";
}

type D = Record<string, unknown>;
const titleOf = (d: D): string => (typeof d.title === "string" ? `“${d.title}”` : "a task");
const nodeOf = (d: D): string => (typeof d.node === "string" ? ` on ${d.node}` : "");
const svcOf = (d: D): string => `${str(d.service, "A service")}${nodeOf(d)}`;
const whyOf = (d: D): string => (typeof d.reason === "string" && d.reason ? `: ${d.reason}` : "");

// One sentence builder per known type, built once. Looked up with Object.hasOwn so "constructor" is not a type.
const LABELS: Record<string, (d: D) => string> = {
  "task.queued": (d) => `Queued ${titleOf(d)}`,
  "task.awaiting_approval": (d) => `${titleOf(d)} is waiting for approval`,
  "task.starting": (d) => `Starting ${titleOf(d)}${nodeOf(d)}`,
  "task.working": (d) => `${titleOf(d)} is working${nodeOf(d)}`,
  "task.blocked": (d) => `${titleOf(d)} was blocked by a denied permission`,
  "task.review": (d) => `${titleOf(d)} is ready for review`,
  "task.failed": (d) => `${titleOf(d)} failed`,
  "task.interrupted": (d) => `${titleOf(d)} was interrupted`,
  "task.capped": (d) => `${titleOf(d)} hit its cap and needs a decision`,
  "task.done": (d) => `${titleOf(d)} is done`,
  "task.cancelled": (d) => `${titleOf(d)} was cancelled`,
  "task.approved": (d) => `Approved ${titleOf(d)}`,
  "task.unreachable": (d) => `Couldn't reach the runner for ${titleOf(d)}`,
  "task.cleaned_up": (d) => `Removed the worktree of ${titleOf(d)}`,
  "task.accepted_partial": (d) => `${titleOf(d)} was accepted as partial${typeof d.reason === "string" ? `: ${d.reason}` : ""}`,
  "node.ceiling": (d) => `Set ${str(d.node, "a node")}'s highest mode to ${str(d.mode, "")}`,
  "node.disk_low": (d) => d.state === "cleared" ? `Disk space on ${str(d.node, "a node")} is back to normal` : `Disk space is low on ${str(d.node, "a node")}`,
  "node.swap_high": (d) => d.state === "cleared" ? `Swap use on ${str(d.node, "a node")} is back to normal` : `Swap use is high on ${str(d.node, "a node")}`,
  "node.runner_offline": (d) => `The runner on ${str(d.name ?? d.node, "a node")} went offline${whyOf(d)}`,
  "node.runner_online": (d) => `The runner on ${str(d.name ?? d.node, "a node")} is back online`,
  "model.state": (d) => `${str(d.model, "A model")} on ${str(d.node, "a node")}: ${str(d.state, "")}`,
  "model.install": (d) => `Install of ${str(d.model, "a model")} on ${str(d.node, "a node")} requested`,
  "model.remove": (d) => `Removal of ${str(d.model, "a model")} from ${str(d.node, "a node")} requested`,
  "service.alert": (d) => `${svcOf(d)} needs attention${whyOf(d)}`,
  "service.heal": (d) => `Healing ${svcOf(d)}${whyOf(d)}`,
  "service.restarted": (d) => `Restarted ${svcOf(d)}${whyOf(d)}`,
  "service.restart_failed": (d) => `Could not restart ${svcOf(d)}${whyOf(d)}`,
  "service.recovered": (d) => `${svcOf(d)} recovered${whyOf(d)}`,
  "budget.rules_invalid": (d) => `The budget rules are invalid${typeof d.error === "string" ? `: ${d.error}` : ""}`,
  "budget.rules_changed": (d) => `The budget rules were changed${typeof d.author === "string" ? ` by ${d.author}` : ""}`,
  "budget.hold_changed": (d) => `A budget hold was changed${typeof d.account === "string" ? ` for ${d.account}` : ""}`,
  "budget.hold_invalid": (d) => `A budget hold is invalid${typeof d.error === "string" ? `: ${d.error}` : ""}`,
  "budget.limit": (d) => `${str(d.model, "A model")} hit a usage limit${typeof d.account === "string" ? ` on ${d.account}` : ""}`,
  "budget.limit_reset": (d) => `Usage limit cleared${typeof d.account === "string" ? ` for ${d.account}` : ""}`,
  "budget.limit_unrecognised": (d) => `A limit message was not recognised for ${str(d.model, "a model")}`,
  "budget.soft": (d) => `${str(d.key, "A model")} reached its soft budget`,
  "budget.refused": (d) => `A task was refused by the budget rules${whyOf(d)}`,
  "budget.queued": (d) => `A task was queued by the budget rules${whyOf(d)}`,
  "budget.rerouted": (d) => `A task was rerouted by the budget rules${whyOf(d)}`,
  "budget.large_prompt": (d) => `A large prompt was sent${typeof d.bytes === "number" ? ` (${d.bytes} bytes)` : ""}`,
};

/** Plain-language summary of an event. */
export function describeEvent(type: string, data: Record<string, unknown> | null): string {
  const d = data ?? {};
  if (Object.hasOwn(LABELS, type)) return LABELS[type](d);
  const known = extraEventText(type, data);
  if (known) return known;
  return `${typeWords(type)}${subject(d)}`;
}

export interface EventRow { event: FleetEvent; count: number }

// `state` and `mode` are part of the subject: "disk low" then "cleared" on one node are two transitions, not a repeat.
const subjectKey = (d: D): string => JSON.stringify([d.node, d.service, d.account, d.model, d.key, d.state, d.mode].map((v) => v ?? null));

const sameKind = (a: FleetEvent, b: FleetEvent): boolean =>
  a.type === b.type && a.task_id === b.task_id && subjectKey(a.data ?? {}) === subjectKey(b.data ?? {});

/**
 * Fold rows with the same type and subject into one row with a count, within one group (Activity's time group).
 * Rows arrive newest first, so the first row of each kind is the newest and is the one kept. Rows in different
 * groups never fold. With no `groupOf` only consecutive rows fold (the only caller, Activity, passes its time group).
 */
export function collapseEvents(rows: FleetEvent[], groupOf?: (e: FleetEvent) => string): EventRow[] {
  const out: EventRow[] = [];
  const open = new Map<string, EventRow[]>();
  for (const event of rows) {
    const g = groupOf ? groupOf(event) : "";
    const candidates = groupOf ? open.get(g) ?? [] : out.slice(-1);
    const kept = candidates.find((r) => sameKind(r.event, event));
    if (kept) { kept.count += 1; continue; }
    const row = { event, count: 1 };
    out.push(row);
    open.set(g, [...(open.get(g) ?? []), row]);
  }
  return out;
}
