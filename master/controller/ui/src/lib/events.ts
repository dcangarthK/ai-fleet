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

/** Plain-language summary of an event. */
export function describeEvent(type: string, data: Record<string, unknown> | null): string {
  const d = data ?? {};
  const title = typeof d.title === "string" ? `“${d.title}”` : "a task";
  const node = typeof d.node === "string" ? ` on ${d.node}` : "";
  const svc = `${str(d.service, "A service")}${node}`;
  const why = typeof d.reason === "string" && d.reason ? `: ${d.reason}` : "";
  const map: Record<string, string> = {
    "task.queued": `Queued ${title}`,
    "task.awaiting_approval": `${title} is waiting for approval`,
    "task.starting": `Starting ${title}${node}`,
    "task.working": `${title} is working${node}`,
    "task.blocked": `${title} was blocked by a denied permission`,
    "task.review": `${title} is ready for review`,
    "task.failed": `${title} failed`,
    "task.interrupted": `${title} was interrupted`,
    "task.capped": `${title} hit its cap and needs a decision`,
    "task.done": `${title} is done`,
    "task.cancelled": `${title} was cancelled`,
    "task.approved": `Approved ${title}`,
    "task.unreachable": `Couldn't reach the runner for ${title}`,
    "task.cleaned_up": `Removed the worktree of ${title}`,
    "task.accepted_partial": `${title} was accepted as partial${typeof d.reason === "string" ? `: ${d.reason}` : ""}`,
    "node.ceiling": `Set ${str(d.node, "a node")}'s highest mode to ${str(d.mode, "")}`,
    "node.disk_low": d.state === "cleared" ? `Disk space on ${str(d.node, "a node")} is back to normal` : `Disk space is low on ${str(d.node, "a node")}`,
    "node.swap_high": d.state === "cleared" ? `Swap use on ${str(d.node, "a node")} is back to normal` : `Swap use is high on ${str(d.node, "a node")}`,
    "node.runner_offline": `The runner on ${str(d.name ?? d.node, "a node")} went offline${why}`,
    "node.runner_online": `The runner on ${str(d.name ?? d.node, "a node")} is back online`,
    "model.state": `${str(d.model, "A model")} on ${str(d.node, "a node")}: ${str(d.state, "")}`,
    "model.install": `Install of ${str(d.model, "a model")} on ${str(d.node, "a node")} requested`,
    "model.remove": `Removal of ${str(d.model, "a model")} from ${str(d.node, "a node")} requested`,
    "service.alert": `${svc} needs attention${why}`,
    "service.heal": `Healing ${svc}${why}`,
    "service.restarted": `Restarted ${svc}${why}`,
    "service.restart_failed": `Could not restart ${svc}${why}`,
    "service.recovered": `${svc} recovered${why}`,
    "budget.rules_invalid": `The budget rules are invalid${typeof d.error === "string" ? `: ${d.error}` : ""}`,
    "budget.rules_changed": `The budget rules were changed${typeof d.author === "string" ? ` by ${d.author}` : ""}`,
    "budget.hold_changed": `A budget hold was changed${typeof d.account === "string" ? ` for ${d.account}` : ""}`,
    "budget.hold_invalid": `A budget hold is invalid${typeof d.error === "string" ? `: ${d.error}` : ""}`,
    "budget.limit": `${str(d.model, "A model")} hit a usage limit${typeof d.account === "string" ? ` on ${d.account}` : ""}`,
    "budget.limit_reset": `Usage limit cleared${typeof d.account === "string" ? ` for ${d.account}` : ""}`,
    "budget.limit_unrecognised": `A limit message was not recognised for ${str(d.model, "a model")}`,
    "budget.soft": `${str(d.key, "A model")} reached its soft budget`,
    "budget.refused": `A task was refused by the budget rules${why}`,
    "budget.queued": `A task was queued by the budget rules${why}`,
    "budget.rerouted": `A task was rerouted by the budget rules${why}`,
    "budget.large_prompt": `A large prompt was sent${typeof d.bytes === "number" ? ` (${d.bytes} bytes)` : ""}`,
  };
  if (map[type]) return map[type];
  const known = extraEventText(type, data);
  if (known) return known;
  return `${typeWords(type)}${subject(d)}`;
}

export interface EventRow { event: FleetEvent; count: number }

const sameKind = (a: FleetEvent, b: FleetEvent): boolean =>
  a.type === b.type && a.task_id === b.task_id && JSON.stringify(a.data?.node ?? a.data?.service ?? null) === JSON.stringify(b.data?.node ?? b.data?.service ?? null);

/** Collapse consecutive rows with the same type and subject into one row with a count. The first row of a run is kept. */
export function collapseEvents(rows: FleetEvent[]): EventRow[] {
  const out: EventRow[] = [];
  for (const event of rows) {
    const last = out[out.length - 1];
    if (last && sameKind(last.event, event)) last.count += 1;
    else out.push({ event, count: 1 });
  }
  return out;
}
