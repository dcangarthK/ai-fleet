// What the Complete button does in each state (docs/SPEC-controller-intelligence.md C1).
// Pure, so the rule is testable without rendering.
import { PARTIAL } from "./states";

export const REASON_MAX = 300;

export interface CompleteControl { label: "Complete" | "Accept as partial"; disabled: boolean; needsReason: boolean }

export function completeControl(state: string): CompleteControl {
  if (state === "review") return { label: "Complete", disabled: false, needsReason: false };
  if (PARTIAL.has(state)) return { label: "Accept as partial", disabled: false, needsReason: true };
  return { label: "Complete", disabled: true, needsReason: false };
}

/** The body the server wants to close a task that has no accepted result, or why it can't be built. */
export function acceptPartialBody(reason: string): { body: { accept_partial: true; reason: string } } | { error: string } {
  const text = reason.trim();
  if (!text) return { error: "Say why this is good enough (1 to 300 characters)." };
  if (text.length > REASON_MAX) return { error: `The reason is ${text.length} characters; the limit is ${REASON_MAX}.` };
  return { body: { accept_partial: true, reason: text } };
}

export interface PartialDeps {
  confirm: (o: { title: string; message: string; confirmLabel: string }) => Promise<boolean>;
  post: (path: string, body: { accept_partial: true; reason: string }) => Promise<unknown>;
}

/** Validate, ask, then post the accept-as-partial body. `{ok:false}` with no error means the person said no. */
export async function submitPartial(id: string, reason: string, deps: PartialDeps): Promise<{ ok: true } | { ok: false; error?: string }> {
  const r = acceptPartialBody(reason);
  if ("error" in r) return { ok: false, error: r.error };
  const path = `/api/tasks/${id}/complete`;
  const yes = await deps.confirm({ title: "Accept as partial?", message: `POST ${path}  body: ${JSON.stringify(r.body)}`, confirmLabel: "Accept as partial" });
  if (!yes) return { ok: false };
  await deps.post(path, r.body);
  return { ok: true };
}
