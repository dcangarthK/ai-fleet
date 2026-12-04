// The one module that names the task-state sets. Keep in step with master/controller/task_state.py
// (tests/test_ui_states.py compares STATE in format.ts with ACTIVE | SETTLED there).
const set = (...s: string[]): ReadonlySet<string> => new Set(s);

/** Still moving through the queue or running. */
export const ACTIVE = set("queued", "awaiting_approval", "starting", "working");
/** Stopped, one way or another. `capped` is not a failure but needs a decision. */
export const SETTLED = set("review", "failed", "blocked", "interrupted", "done", "cancelled", "capped");
/** A task that can be messaged to continue. */
export const RESUMABLE = set("review", "failed", "blocked", "interrupted", "capped");
/** Ended without an accepted result. */
export const FAILURE = set("failed", "interrupted", "capped");
/** Ended without an accepted result, so closing it needs "Accept as partial" with a reason. */
export const PARTIAL = set(...FAILURE, "blocked");
/** Using a runner slot or waiting for one. */
export const RUNNING = set("queued", "starting", "working");
/** Active, or stopped waiting for a person (blocked). */
export const LIVE = set(...ACTIVE, "blocked");
/** Chain-strip "bad": failures and cancellation. */
export const BAD = set(...FAILURE, "cancelled");
