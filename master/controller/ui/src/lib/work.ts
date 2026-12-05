// Work page logic (docs/SPEC-ui-revamp.md sections 3, 4, 6a). Pure functions, so they're testable.
// The list comes from GET /api/work (lineage.ts WorkItem); the detail from GET /api/work/{root} (WorkDetail below).
import { ApiError, rootIdOf } from "./api";
import type { WorkItem } from "./lineage";
import { ACTIVE, BAD, LIVE, RUNNING, SETTLED } from "./states";

// ---------- API shapes (master/controller/ui_api.py) ----------

export interface Tokens { turns: number; input: number; cache_read: number; cache_write: number; output: number }
export interface GateSummary { passed: boolean | null | undefined; tail: string; state?: "not_run" | "timed_out" | "error" }
export interface PlannedStage { stage: string; agent: string; model?: string; profile?: string }

export interface DetailAttempt {
  id: string;
  parent_id: string | null;
  title: string | null;
  state: string;
  kind: string | null;
  stage: string | null;
  agent: string;
  model: string | null;
  account: string | null;
  account_label: string | null;
  node: string | null;
  branch: string | null;
  created_at: number | null;
  ended_at: number | null;
  gate: GateSummary | null;
  exit_code: number | null;
  /** The outcome kind (merged, done, abandoned) on a root; not a review verdict. */
  verdict: string | null;
  resolution: { kind: string; [k: string]: unknown } | null;
  /** The task that replaced this one; absent on a controller that does not send it. */
  superseded_by: string | null;
  result_excerpt: string;
  tokens: Tokens | null;
}

export interface WorkDetail {
  root_id: string;
  title: string | null;
  state: string | null;
  repo: string | null;
  chain: PlannedStage[] | string | null;
  attempts: DetailAttempt[];
  tokens: Tokens;
  /** True when the controller capped the attempts list (200). */
  truncated?: boolean;
}

export interface AskResponse { answer: string; citations: number[]; model: string; local: boolean }

// ---------- stages and the chain strip ----------

/** Canonical order of the chain strip. Stages not listed sort between final and merge. */
export const STAGE_ORDER = ["spec", "build", "gate", "fix", "review", "re-review", "final", "merge"] as const;
export const MAX_GATE_ROUNDS = 3;
const UNKNOWN_RANK = STAGE_ORDER.indexOf("final") + 0.5;

const STAGE_ALIAS: Record<string, string> = { "final-review": "final", "security-review": "review" };

export function normStage(raw: string): string {
  const v = raw.trim().toLowerCase().replace(/_/g, "-");
  return STAGE_ALIAS[v] ?? v;
}

/** Which stage an attempt belongs to: its stage, else its kind, else its link, else "build". */
export function stageOf(a: { stage?: string | null; kind?: string | null; link?: string | null }): string {
  return normStage(a.stage || a.kind || a.link || "build");
}

export const STAGE_LABEL: Record<string, string> = {
  spec: "Spec", build: "Build", gate: "Gate", fix: "Fix", review: "Review", "re-review": "Re-review", final: "Final", merge: "Merge",
};
export const stageLabel = (s: string): string => STAGE_LABEL[s] ?? (s.charAt(0).toUpperCase() + s.slice(1));

const rankOf = (s: string): number => { const i = (STAGE_ORDER as readonly string[]).indexOf(s); return i < 0 ? UNKNOWN_RANK : i; };

/**
 * The server's needs-you rule (master/controller/ui_api.py `_needs_you`): waiting on approval, blocked, or capped with
 * no resolution and not superseded. Detail and work-list attempts both carry `resolution` and `superseded_by`.
 * A work-list entry is one RUN of a task; an earlier run (`current === false`) was resumed and never needs the owner.
 * No `current` field (detail attempts, old fixtures) counts as current.
 */
export function attemptNeedsOwner(a: { state: string; resolution?: unknown; superseded_by?: string | null; current?: boolean }): boolean {
  if (a.current === false) return false;
  if (a.state === "awaiting_approval" || a.state === "blocked") return true;
  return a.state === "capped" && !a.resolution && !a.superseded_by;
}

/**
 * Where a failed work-detail load should go: a 404 that names a root (the id was a child task) goes to that root with the
 * task id in the hash, so the attempt is selected. Any other error returns null and the page shows its error state.
 */
export function detailRedirect(err: unknown, id: string): string | null {
  const root = rootIdOf(err);
  return root ? `/work/${encodeURIComponent(root)}#${encodeURIComponent(id)}` : null;
}

/** Retry a failed detail load once, but never a 4xx: it will not change, and retrying only delays the error state. */
export function retryDetail(failures: number, err: unknown): boolean {
  if (err instanceof ApiError && err.status >= 400 && err.status < 500) return false;
  return failures < 1;
}

/**
 * How often the detail page refetches: faster while an attempt runs, slower otherwise. Only a 4xx stops it, because it
 * will not change; a failed refetch after a good load keeps polling so the page recovers by itself.
 */
export function detailPollMs(err: unknown, attempts: { state: string }[]): number | false {
  if (err instanceof ApiError && err.status >= 400 && err.status < 500) return false;
  return attempts.some((a) => ACTIVE.has(a.state)) ? 5000 : 30_000;
}

/** The notice under a failed refetch that kept the old data. The wording follows the polling rule: only a 4xx stops retrying. */
export function refreshNotice(err: unknown): { retries: boolean; text: string } {
  const retries = detailPollMs(err, []) !== false;
  return retries
    ? { retries, text: "The last refresh failed. Showing the data from before; it will try again." }
    : { retries, text: "This item could not be refreshed and will not retry. Showing the data from before. Reload the page to fetch it again." };
}

/**
 * The attempt to select because the URL hash changed to name one, or null. `applied` is the hash already acted on, so a
 * later hand pick stays until the hash changes again. A hash naming no attempt (a log line like #L12) selects nothing.
 */
export function hashSelection(attempts: { id: string }[], hash: string, applied: string | null): string | null {
  const named = hash.replace(/^#/, "");
  if (!named || hash === applied) return null;
  return attempts.some((a) => a.id === named) ? named : null;
}

/** The attempt the detail page opens on: the one named in the URL hash, else the newest that needs the owner, else the newest. */
export function defaultAttemptId(attempts: DetailAttempt[], hash: string): string | undefined {
  const named = hash.replace(/^#/, "");
  if (named && attempts.some((a) => a.id === named)) return named;
  return ([...attempts].reverse().find(attemptNeedsOwner) ?? attempts[attempts.length - 1])?.id;
}

const ACTIVE_STATES = LIVE;
const BAD_STATES = BAD;
const RUNNING_STATES = RUNNING;

export type StageStatus = "done" | "now" | "bad" | "plan";

export interface ChainStage {
  name: string;
  label: string;
  status: StageStatus;
  model: string | null;
  account: string | null;
  node: string | null;
  attempts: number;
  /** "1 attempt", "attempt 2, working", "failed, 1 of 3", "planned". */
  detail: string;
  /** Ids of the attempts in this stage (empty when only planned). */
  taskIds: string[];
  /** The stage's latest attempt. */
  taskId: string | null;
  planned: boolean;
  /** Parsed review verdict of the stage's latest attempt, when it has one. */
  verdict: Verdict | null;
}

export function plannedChain(chain: WorkDetail["chain"]): PlannedStage[] {
  let value: unknown = chain;
  if (typeof value === "string") {
    try { value = JSON.parse(value); } catch { value = null; }
  }
  if (!Array.isArray(value)) return [];
  return value.filter((s): s is PlannedStage => !!s && typeof s === "object" && typeof (s as PlannedStage).stage === "string")
    .map((s) => ({ ...s, stage: normStage(s.stage) }));
}

const modelOf = (a: DetailAttempt): string | null => a.model || a.agent || null;
const accountOf = (a: DetailAttempt): string | null => a.account_label || a.account || null;
const stateWord = (s: string): string => s.replace(/_/g, " ");

/** Gate evidence across attempts: rounds run, failures, and the latest result. */
export function gateRounds(attempts: DetailAttempt[]): { rounds: number; failed: number; last: DetailAttempt | null; max: number } {
  const gated = attempts.filter((a) => a.gate); // the server sends null for no_gate and skipped
  return { rounds: gated.length, failed: gated.filter((a) => a.gate?.passed === false).length, last: gated[gated.length - 1] ?? null, max: MAX_GATE_ROUNDS };
}

/** The gate line for a work item: "No gate" when no attempt has a real result, "Gate did not run" in the bad tone. */
export function gateText(g: ReturnType<typeof gateRounds>): { text: string; tone: "ok" | "bad" | "quiet" } {
  if (g.rounds === 0 || !g.last?.gate) return { text: "No gate", tone: "quiet" };
  if (g.last.gate.state === "not_run") return { text: "Gate did not run", tone: "bad" };
  if (g.last.gate.state === "timed_out") return { text: "Gate timed out", tone: "bad" };
  if (g.last.gate.state === "error") return { text: "Gate error", tone: "bad" };
  if (g.last.gate.passed === true) return { text: "Gate passed", tone: "ok" };
  if (g.last.gate.passed === false) return { text: "Gate failed", tone: "bad" };
  // No result yet: only an attempt that is still going can be running the gate.
  if (SETTLED.has(g.last.state)) return { text: "Gate did not finish", tone: "bad" };
  return { text: "Gate running", tone: "quiet" };
}

/**
 * The chain strip: one stage per name, actual attempts first, then planned stages that have not started.
 * Order is STAGE_ORDER, then first seen. Status comes from the stage's latest attempt; the gate stage from the
 * gate results (a failed round is "failed, 1 of 3").
 */
export function deriveChain(detail: Pick<WorkDetail, "attempts" | "chain">): ChainStage[] {
  const groups = new Map<string, DetailAttempt[]>();
  for (const a of detail.attempts) {
    const s = stageOf(a);
    groups.set(s, [...(groups.get(s) ?? []), a]);
  }
  const planned = plannedChain(detail.chain);
  const plan = new Map(planned.map((p) => [p.stage, p]));
  const gate = gateRounds(detail.attempts);
  const names = new Set<string>([...groups.keys(), ...plan.keys()]);
  if (gate.rounds > 0) names.add("gate");
  // A planned gate that never ran on finished work is noise, not "planned".
  if (gate.rounds === 0 && !groups.has("gate") && !detail.attempts.some((a) => ACTIVE_STATES.has(a.state))) names.delete("gate");
  const first = new Map([...names].map((n, i) => [n, i]));

  const stages: ChainStage[] = [...names].map((name): ChainStage => {
    const p = plan.get(name);
    if (name === "gate" && gate.rounds > 0) return gateStage(gate, detail.attempts);
    const list = groups.get(name) ?? [];
    if (list.length === 0) {
      return { name, label: stageLabel(name), status: "plan", model: p?.model ?? p?.agent ?? null, account: p?.profile ?? null, node: null,
        attempts: 0, detail: "planned", taskIds: [], taskId: null, planned: true, verdict: null };
    }
    // The chip shows the attempt that needs the owner when there is one, not whatever ran last.
    const last = [...list].reverse().find(attemptNeedsOwner) ?? list[list.length - 1];
    const status: StageStatus = ACTIVE_STATES.has(last.state) ? "now" : BAD_STATES.has(last.state) ? "bad" : "done";
    const n = list.length;
    const detailText = status === "now" ? `${n > 1 ? `attempt ${n}, ` : ""}${stateWord(last.state)}`
      : status === "bad" ? `${stateWord(last.state)}${n > 1 ? `, attempt ${n}` : ""}` : `${n} attempt${n > 1 ? "s" : ""}`;
    return { name, label: stageLabel(name), status, model: modelOf(last), account: accountOf(last), node: last.node, attempts: n, detail: detailText,
      taskIds: list.map((a) => a.id), taskId: last.id, planned: false, verdict: parseVerdict(last.result_excerpt) };
  });
  return stages.sort((a, b) => rankOf(a.name) - rankOf(b.name) || (first.get(a.name) ?? 0) - (first.get(b.name) ?? 0));
}

function gateStage(g: ReturnType<typeof gateRounds>, attempts: DetailAttempt[]): ChainStage {
  const last = g.last as DetailAttempt;
  const passed = last.gate?.passed;
  const waiting = last.state === "queued" || last.state === "awaiting_approval";
  const unfinished = SETTLED.has(last.state);
  const notRun = last.gate?.state === "not_run";
  const status: StageStatus = passed === true ? "done" : passed === false || unfinished ? "bad" : waiting ? "plan" : "now";
  const gs = last.gate?.state;
  const detail = notRun ? "did not run" : gs === "timed_out" ? "timed out" : gs === "error" ? "error" : passed === false ? `failed, ${g.failed} of ${g.max}` : passed === true ? `passed, round ${g.rounds}`
    : unfinished ? "did not finish" : waiting ? "waiting for build" : "running";
  return { name: "gate", label: "Gate", status, model: "fleet-gate", account: last.node, node: last.node, attempts: g.rounds, detail,
    taskIds: attempts.filter((a) => a.gate).map((a) => a.id), taskId: last.id, planned: false, verdict: null };
}

/** The stage the work is at: the first one running, else the first failed, else the first planned; null when all done. */
export function currentStage(chain: ChainStage[]): ChainStage | null {
  return chain.find((s) => s.status === "now") ?? chain.find((s) => s.status === "bad") ?? chain.find((s) => s.status === "plan") ?? null;
}

export function chainSummary(chain: ChainStage[]): string {
  const cur = currentStage(chain);
  const done = chain.filter((s) => s.status === "done").length;
  return cur ? `${cur.label}: ${cur.detail} (${done} of ${chain.length} stages done)` : `All ${chain.length} stages done`;
}

// ---------- "Why?" ----------

export interface DecisionLike { id: number; task_id: string | null; decision: string; reason: string }

const STAGE_WHY: Record<string, string> = {
  spec: "Specs and plans are guidance work, so they go to the model that reviews rather than builds (paid-model rule 0).",
  build: "Builds default to Sonnet; Opus and Codex are for hard or security-critical builds only.",
  gate: "The runner runs the gate once after a build or fix. A failed round goes back to the builder; after 3 failed rounds it escalates to you.",
  fix: "Fix rounds keep the builder's model so the session context carries over. Max 3 gate rounds.",
  review: "The reviewer must differ from the builder. One paid reviewer per round; Codex only for security-sensitive changes.",
  "re-review": "Re-reviews go to the same reviewer and see only the delta since the last review.",
  final: "One final whole-branch review per batch, by Codex at medium or high effort.",
  merge: "Merges are mechanical, so Haiku or Sonnet, never Codex. They run after review and final are green.",
};

/** Controller decisions about a stage's tasks (budget refusals, queue waits, reroutes), then the standing rule for the stage. */
export function whyStage(stage: ChainStage, decisions: DecisionLike[]): { lines: string[]; source: string } {
  const mine = decisions.filter((d) => d.task_id && stage.taskIds.includes(d.task_id));
  const lines = mine.map((d) => `${d.decision}: ${d.reason}`);
  if (STAGE_WHY[stage.name]) lines.push(STAGE_WHY[stage.name]);
  if (stage.planned) lines.push("Planned only: nothing has started for this stage yet.");
  const source = mine.length ? `budget decision${mine.length > 1 ? "s" : ""} ${mine.map((d) => `#${d.id}`).join(", ")}` : stage.taskId ? `task ${stage.taskId}` : "work item chain";
  return { lines, source };
}

/** Anomaly: the same model built and reviewed (spec 6a). Null when there is no overlap. */
export function sameModelWarning(chain: ChainStage[]): string | null {
  const built = chain.filter((s) => (s.name === "build" || s.name === "fix") && !s.planned).map((s) => s.model).filter(Boolean);
  const reviewed = chain.filter((s) => ["review", "re-review", "final"].includes(s.name) && !s.planned).map((s) => s.model).filter(Boolean);
  const clash = reviewed.find((m) => built.includes(m));
  return clash ? `${clash} built and reviewed this work. A reviewer must differ from the builder unless the waiver is recorded.` : null;
}

// ---------- findings and verdicts from review text ----------

export type Severity = "HIGH" | "MED" | "LOW";
export interface Finding { severity: Severity; title: string; detail: string; cites: number[] }
export type Verdict = "approved" | "changes" | "rejected" | "abstain";

// opening bracket or bold (optional), severity, closing bracket and/or ":" or dash (optional), title. A bare
// "High level overview" has neither opener nor delimiter, so it is not a finding.
const FINDING_RE = /^\s*(?:[-*•]\s*)?([[(*#]+\s*)?(HIGH|MED(?:IUM)?|LOW)\b([\]):*]*\s*[:\-–—]?)\s*(.*)$/i;
const CITE_RE = /\[L(\d+)\]/g;

export function citesIn(text: string): number[] {
  return [...new Set([...text.matchAll(CITE_RE)].map((m) => Number(m[1])))].sort((a, b) => a - b);
}

/** A severity word starts a finding only with a closed bracket/bold opener, or a ":" / spaced dash followed by text.
 * "High level overview", "High-level" and "# High level" are prose, not findings. */
function isFindingHead(opener: string, delim: string, title: string): boolean {
  const o = opener.trim();
  const closed = /[\]):*]/.test(delim);
  if (o && !o.startsWith("#") && closed) return true;
  // A bare "HIGH:" heads a finding whose text is on the indented lines below.
  if (!title.trim()) return /:/.test(delim);
  // A dash counts only when spaced off the word ("LOW - nit"); "High-level" is a hyphenated word.
  return /:/.test(delim) || /^\s+[\-–—]/.test(delim);
}

/** HIGH/MED/LOW blocks from review output: "HIGH: title", an indented line or two of detail. */
export function parseFindings(text: string | null | undefined): Finding[] {
  const out: Finding[] = [];
  let open: Finding | null = null;
  for (const line of (text ?? "").split("\n")) {
    const m = FINDING_RE.exec(line);
    if (m && isFindingHead(m[1] ?? "", m[3] ?? "", m[4] ?? "")) {
      const sev = m[2].toUpperCase();
      open = { severity: sev.startsWith("MED") ? "MED" : (sev as Severity), title: (m[4] ?? "").replace(/\*+/g, "").trim(), detail: "", cites: [] };
      out.push(open);
    } else if (open && /^\s+\S/.test(line)) {
      open.detail = `${open.detail}${open.detail ? " " : ""}${line.trim()}`;
    } else if (!line.trim()) {
      continue;
    } else {
      open = null;
    }
  }
  for (const f of out) if (!f.title && f.detail) { f.title = f.detail; f.detail = ""; }
  for (const f of out) f.cites = citesIn(`${f.title} ${f.detail}`);
  return out;
}

export function severityCounts(findings: Finding[]): Record<Severity, number> {
  return { HIGH: findings.filter((f) => f.severity === "HIGH").length, MED: findings.filter((f) => f.severity === "MED").length, LOW: findings.filter((f) => f.severity === "LOW").length };
}

const VERDICT_RE = /verdict\s*[:=-]\s*\**\s*(approve[sd]?|lgtm|ship|pass(?:ed)?|changes[ _-]requested|request[ _-]changes|needs[ _-]changes|reject(?:ed)?|block(?:ed)?|abstain)/i;

export function parseVerdict(text: string | null | undefined): Verdict | null {
  const m = VERDICT_RE.exec(text ?? "");
  if (!m) return null;
  const v = m[1].toLowerCase();
  if (v.startsWith("approve") || v === "lgtm" || v === "ship" || v.startsWith("pass")) return "approved";
  if (v.startsWith("abstain")) return "abstain";
  if (v.startsWith("reject") || v.startsWith("block")) return "rejected";
  return "changes";
}

export const VERDICT_LABEL: Record<Verdict, string> = { approved: "Approved", changes: "Changes requested", rejected: "Rejected", abstain: "Abstained" };

// ---------- citations in answers ----------

export type AnswerPart = { kind: "text"; text: string } | { kind: "cite"; line: number };

/** Split an answer around `[L123]` so the cites can be buttons. */
export function splitCitations(answer: string): AnswerPart[] {
  const out: AnswerPart[] = [];
  let at = 0;
  for (const m of answer.matchAll(CITE_RE)) {
    const i = m.index ?? 0;
    if (i > at) out.push({ kind: "text", text: answer.slice(at, i) });
    out.push({ kind: "cite", line: Number(m[1]) });
    at = i + m[0].length;
  }
  if (at < answer.length) out.push({ kind: "text", text: answer.slice(at) });
  return out;
}

export const ASK_SUGGESTIONS = ["Why did the gate fail?", "What did the latest attempt change?", "What is left to do?"];

// ---------- diff files ----------

export interface DiffFile { path: string; added: number; removed: number; text: string }

/** Split a unified diff into files for the tree. Falls back to one pseudo-file when there are no file headers. */
export function splitDiff(diff: string): DiffFile[] {
  if (!diff.trim()) return [];
  const files: DiffFile[] = [];
  let cur: DiffFile | null = null;
  for (const line of diff.split("\n")) {
    const head = /^diff --git a\/(.+?) b\/(.+)$/.exec(line);
    if (head) {
      cur = { path: head[2], added: 0, removed: 0, text: "" };
      files.push(cur);
    }
    if (!cur) {
      cur = { path: "(changes)", added: 0, removed: 0, text: "" };
      files.push(cur);
    }
    cur.text += `${line}\n`;
    if (line.startsWith("+") && !line.startsWith("+++")) cur.added++;
    else if (line.startsWith("-") && !line.startsWith("---")) cur.removed++;
  }
  return files;
}

/** DOM id for a diff file, so the tree can scroll to it. */
export const diffAnchor = (path: string): string => `diff-${path.replace(/[^A-Za-z0-9_-]+/g, "-")}`;

/** A commit hash: 7 to 40 hex characters, nothing else. */
export const isCommitHash = (s: string): boolean => /^[0-9a-f]{7,40}$/i.test(s.trim());

// ---------- "Why?" per attempt ----------

/** Why an attempt ran where it did: its model, account, kind and the standing budget rule for its stage. Uses only the detail response. */
export function whyAttempt(a: DetailAttempt): { model: string; account: string; kind: string; rule: string } {
  const stage = stageOf(a);
  return {
    model: a.model || a.agent || "unknown",
    account: a.account_label || a.account || "default account",
    kind: a.kind || stage,
    rule: STAGE_WHY[stage] ?? "No standing budget rule is recorded for this stage.",
  };
}

// ---------- work list ----------

/** "needs" is the server rule (an attempt waits for the owner); "check" is other attention items such as failures. */
export type GroupId = "needs" | "check" | "running" | "paused" | "merge" | "done";
export const GROUP_LABEL: Record<GroupId, string> = { needs: "Need you", check: "To check", running: "Running", paused: "Paused", merge: "Waiting merge", done: "Done" };
export const GROUP_ORDER: GroupId[] = ["needs", "check", "running", "paused", "merge", "done"];

export const latestAttempt = (item: WorkItem) => item.attempts[item.attempts.length - 1];

/** The group a work item sits in, from its outcome and its latest attempt as the controller displays it. */
export function groupOf(item: WorkItem): GroupId {
  if (item.attempts.some(attemptNeedsOwner)) return "needs";
  if (item.outcome) return "done";
  const last = latestAttempt(item);
  const tone = last?.display?.tone ?? item.display.tone;
  if (last && RUNNING_STATES.has(last.state)) return "running";
  if (tone === "attention") return "check";
  if (tone === "paused") return "paused";
  if (tone === "ok" && last?.state === "review") return "merge";
  if (tone === "resolved" || tone === "muted") return "done";
  if (last && ACTIVE_STATES.has(last.state)) return "check";
  return "done";
}

/** A group heading. "Need you" counts tasks, so it names its unit; the other groups count work items. */
export function groupHeading(id: GroupId, items: WorkItem[]): string {
  if (id !== "needs") return `${GROUP_LABEL[id]} (${items.length})`;
  const n = needsOwnerCount(items);
  return `${GROUP_LABEL.needs}: ${n} task${n === 1 ? "" : "s"}`;
}

/** The "Needs me" view's two groups, only those with rows. Only the first one rendered announces its arrivals. */
export function needsGroups<T extends WorkItem>(rows: T[]): { id: "needs" | "check"; items: T[]; quiet: boolean }[] {
  return (["needs", "check"] as const)
    .map((id) => ({ id, items: rows.filter((i) => groupOf(i) === id) }))
    .filter((g) => g.items.length > 0)
    .map((g, k) => ({ ...g, quiet: k > 0 }));
}

export function groupWork(items: WorkItem[]): { id: GroupId; label: string; items: WorkItem[] }[] {
  return GROUP_ORDER.map((id) => ({ id, label: GROUP_LABEL[id], items: items.filter((i) => groupOf(i) === id) })).filter((g) => g.items.length > 0);
}

/** One mark per attempt for the mini chain in the list: d done, b failed, n current, p planned (none yet). */
export function miniChain(item: WorkItem): ("d" | "b" | "n")[] {
  return item.attempts.map((a) => (RUNNING_STATES.has(a.state) || a.state === "blocked" || a.state === "awaiting_approval" ? "n" : BAD_STATES.has(a.state) ? "b" : "d"));
}

export const modelsUsed = (item: WorkItem): string[] => [...new Set(item.attempts.map((a) => a.model || a.agent).filter(Boolean))];

export interface WorkFilters { q: string; model: string; account: string; kind: string; view: string }
export const NO_FILTERS: WorkFilters = { q: "", model: "", account: "", kind: "", view: "all" };

export const VIEWS: { id: string; label: string; test: (i: WorkItem) => boolean }[] = [
  { id: "all", label: "All work", test: () => true },
  { id: "needs", label: "Needs me", test: (i) => groupOf(i) === "needs" || groupOf(i) === "check" },
  { id: "running", label: "Running", test: (i) => groupOf(i) === "running" },
  { id: "merge", label: "Waiting merge", test: (i) => groupOf(i) === "merge" },
  { id: "codex", label: "Codex-bound", test: (i) => i.attempts.some((a) => a.agent === "codex") },
  { id: "done", label: "Done", test: (i) => groupOf(i) === "done" },
];

export function filterWork(items: WorkItem[], f: WorkFilters): WorkItem[] {
  const q = f.q.trim().toLowerCase();
  const view = VIEWS.find((v) => v.id === f.view) ?? VIEWS[0];
  return items.filter((i) => {
    if (!view.test(i)) return false;
    if (q && !`${i.root_id} ${i.title} ${i.attempts.map((a) => `${a.id} ${a.title}`).join(" ")}`.toLowerCase().includes(q)) return false;
    if (f.model && !i.attempts.some((a) => (a.model || a.agent) === f.model)) return false;
    if (f.account && !i.attempts.some((a) => a.account_label === f.account)) return false;
    if (f.kind && !i.attempts.some((a) => (a.kind || a.link) === f.kind)) return false;
    return true;
  });
}

export function filterOptions(items: WorkItem[]): { models: string[]; accounts: string[]; kinds: string[] } {
  const uniq = (xs: (string | null | undefined)[]) => [...new Set(xs.filter((x): x is string => !!x))].sort();
  const all = items.flatMap((i) => i.attempts);
  return { models: uniq(all.map((a) => a.model || a.agent)), accounts: uniq(all.map((a) => a.account_label)), kinds: uniq(all.map((a) => a.kind || a.link)) };
}

/** The work item holding a task id (root or any attempt), for the legacy `?task=` deep link. */
export function findWorkRoot(items: WorkItem[], taskId: string): string | null {
  return items.find((i) => i.root_id === taskId || i.attempts.some((a) => a.id === taskId))?.root_id ?? null;
}

/** Attempts waiting for the owner across the items: the same count as `/api/counts` `needs_you` for the same data. */
export const needsOwnerCount = (items: WorkItem[]): number => items.reduce((n, i) => n + i.attempts.filter(attemptNeedsOwner).length, 0);

/**
 * One sentence under the page title. "Need you" is the server rule; "to check" is the other attention items.
 * `serverNeedsYou` is `/api/counts` `needs_you`, which counts every task; the loaded items are only the newest page,
 * so when the two differ the sentence says how many the loaded items account for. Until counts load there is no
 * server figure to show, and a locally derived one would disagree with the badge, so need-you is left out.
 */
export function workSummary(items: WorkItem[], serverNeedsYou?: number): string {
  const g = (id: GroupId) => items.filter((i) => groupOf(i) === id).length;
  if (items.length === 0) return "No work items yet.";
  const prefix = `${items.length} work item${items.length === 1 ? "" : "s"}.`;
  const rest = `${g("check")} to check, ${g("running")} running, ${g("merge")} waiting to merge.`;
  if (serverNeedsYou === undefined) return `${prefix} ${rest}`;
  const loaded = needsOwnerCount(items);
  const needsText = serverNeedsYou !== loaded
    ? `${serverNeedsYou} need you (${loaded} in the items shown)`
    : `${serverNeedsYou} need you`;
  return `${prefix} ${needsText}, ${rest}`;
}

// ---------- tokens ----------

export const tokenTotal = (t: Tokens | null | undefined): number => (t ? t.input + t.output + t.cache_read + t.cache_write : 0);
