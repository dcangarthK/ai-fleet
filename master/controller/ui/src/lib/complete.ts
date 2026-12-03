// What the Complete button does in each state (docs/SPEC-controller-intelligence.md C1).
// Pure, so the rule is testable without rendering.
export const REASON_MAX = 300;
const PARTIAL = new Set(["capped", "failed", "blocked", "interrupted"]);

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
