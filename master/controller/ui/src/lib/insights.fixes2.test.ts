// Dashboard fixes round 2 (docs/SPEC-dashboard-fixes-2.md): E3 merged blocked work, E6 expired rate windows.
import { describe, expect, it } from "vitest";
import type { Task } from "./api";
import type { BudgetStatus, ModelStatus } from "./budget";
import { briefing, forecasts, nextActions, windowForecast, type Inputs } from "./insights";
import type { Live } from "./live";

const NOW = new Date(2026, 10, 16, 12, 0, 0).getTime() / 1000;
const task = (o: Partial<Task>): Task => ({
  id: "t-1", parent_id: null, title: "Feature", agent: "claude", model: "claude-sonnet-5-5", prompt: "", mode: "auto-edit", repo: "/r",
  gate: null, node_id: "n1", state: "working", created_at: NOW - 100, updated_at: NOW - 10, started_at: null, ended_at: null, session_id: null,
  result: null, denials: [], gate_result: null, exit_code: null, branch: "fleet/t-1", cwd: null, runs: 1, error: null, agent_seconds: 0, ...o,
}) as Task;
const live = (): Live => ({ generated_at: NOW, orchestrator: [], workers: [], queue: [], chains: [], accounts: [], self_reported: [], machines: [], alerts: [] });
const model = (o: Partial<ModelStatus>): ModelStatus => ({ key: "codex", agent: "codex", tier: "scarce", state: "ok", limited_until: null, limit_scope: null, running: 0, max_concurrent: 1, today_tokens: 0, soft: null, hard: null, ...o });
const budget = (...models: ModelStatus[]): BudgetStatus => ({ fleet_only: false, models, rules_version: 1 });
const inp = (o: Partial<Inputs> = {}): Inputs => ({ now: NOW, tasks: [], live: live(), budget: budget(), admin: true, ...o });

describe("E3: blocked work that is already merged", () => {
  it("offers Close with a link to the attempt, and no Approve, when merge_hint is merged", () => {
    const t = task({ id: "t-b", root_id: "t-root", state: "blocked", merge_hint: "merged" });
    const a = nextActions(inp({ tasks: [t] })).find((x) => x.id === "approve:t-b")!;
    expect(a.title).toBe("Close t-b: its work is merged");
    expect(a.action).toBeUndefined();
    expect(a.evidence[0].to).toBe("/work/t-root#t-b");
  });
  it("offers Close when the work item has a merged outcome", () => {
    const t = task({ id: "t-o", root_id: "t-root", state: "awaiting_approval", outcome: { kind: "merged", at: 1 } });
    const a = nextActions(inp({ tasks: [t] })).find((x) => x.id === "approve:t-o")!;
    expect(a.title).toContain("Reject or resolve t-o");
    expect(a.action).toBeUndefined();
  });
  it("blocked and merged keeps the Close wording and names Accept as partial", () => {
    const blocked = nextActions(inp({ tasks: [task({ id: "t-b2", state: "blocked", merge_hint: "merged" })] })).find((x) => x.id === "approve:t-b2")!;
    expect(blocked.title).toBe("Close t-b2: its work is merged");
    expect(blocked.why).toContain("Accept as partial");
    expect(blocked.action).toBeUndefined();
  });
  it("awaiting_approval and merged names Reject or Resolve, which that state has, and no Approve", () => {
    const waiting = nextActions(inp({ tasks: [task({ id: "t-w2", state: "awaiting_approval", merge_hint: "merged" })] })).find((x) => x.id === "approve:t-w2")!;
    expect(waiting.title).toBe("Reject or resolve t-w2: its work is merged");
    expect(waiting.title).not.toContain("Close");
    expect(waiting.why).toContain("Reject");
    expect(waiting.why).toContain("Resolve");
    expect(waiting.why).not.toContain("Accept as partial");
    expect(waiting.action).toBeUndefined();
    expect(waiting.evidence[0].to).toBe("/work/t-w2#t-w2");
  });
  it("keeps Approve and says so when the branch is gone with no merge proof", () => {
    const a = nextActions(inp({ tasks: [task({ id: "t-n", state: "blocked", merge_hint: "no_branch" })] })).find((x) => x.id === "approve:t-n")!;
    expect(a.title).toContain("Blocked; branch gone, check before approving");
    expect(a.action?.label).toBe("Approve");
  });
  it("keeps Approve and the task title for awaiting_approval with the branch gone", () => {
    const a = nextActions(inp({ tasks: [task({ id: "t-w", title: "Add widget", state: "awaiting_approval", merge_hint: "no_branch" })] })).find((x) => x.id === "approve:t-w")!;
    expect(a.title).toContain("Awaiting approval; branch gone, check before approving");
    expect(a.title).toContain("Add widget");
    expect(a.action?.label).toBe("Approve");
  });
  it("does not treat merged_unproven as merged", () => {
    const a = nextActions(inp({ tasks: [task({ id: "t-u", state: "blocked", merge_hint: "merged_unproven" })] })).find((x) => x.id === "approve:t-u")!;
    expect(a.title).toContain("Unblock t-u");
    expect(a.action?.label).toBe("Approve");
  });
  it("blocked without a hint still reads Unblock with Approve", () => {
    const a = nextActions(inp({ tasks: [task({ id: "t-p", state: "blocked" })] })).find((x) => x.id === "approve:t-p")!;
    expect(a.title).toContain("Unblock t-p");
    expect(a.action?.label).toBe("Approve");
  });
});

describe("E6: expired rate windows", () => {
  const acct = (resets_at: number) => ({ account: "a", node: "n", label: null, state: "ok", limited_until: null, limit_scope: null, running: 0,
    rate_limits: { primary: { used_percent: 85, resets_at, window_minutes: 300 }, secondary: null, seen_at: NOW - 100 } });
  const expired = model({ accounts: [acct(NOW - 60)] as never });
  it("is absent from the Briefing once resets_at has passed", () => {
    expect(briefing(inp({ budget: budget(expired) })).sentences.join(" ")).not.toContain("rate window");
  });
  it("is still in the Briefing while the window is open", () => {
    const open = model({ accounts: [acct(NOW + 3600)] as never });
    expect(briefing(inp({ budget: budget(open) })).sentences.join(" ")).toContain("85% of a rate window");
  });
  it("gives no window forecast", () => {
    expect(windowForecast(expired, NOW)).toBeNull();
    expect(forecasts(inp({ budget: budget(expired) })).some((f) => f.id.startsWith("window:"))).toBe(false);
  });
});
