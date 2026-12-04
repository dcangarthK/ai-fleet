import { useState } from "react";
import { post } from "../../lib/api";
import { useRun } from "../../lib/data";
import { REASON_MAX, submitPartial } from "../../lib/complete";
import { Button, Field, Input, useConfirm } from "../ui";
import { ErrorBanner } from "../bits";

/** The reason field and submit button. Presentational, so it renders without providers. */
export function PartialForm({ reason, error, busy, onReason, onSubmit }: {
  reason: string; error: string | null; busy: boolean; onReason: (v: string) => void; onSubmit: () => void;
}) {
  return (
    <div className="row">
      <Field label="Why is this good enough?" error={error} hint={`${reason.length} of ${REASON_MAX}`}>
        {(p) => <Input {...p} maxLength={REASON_MAX} value={reason} onChange={(e) => onReason(e.target.value)} />}
      </Field>
      <Button variant="primary" disabled={busy} onClick={onSubmit}>Accept as partial</Button>
    </div>
  );
}

/**
 * "Accept as partial" for a task that ended without an accepted result (capped, failed, blocked, interrupted).
 * The reason is required (1 to 300 characters), the person confirms, and the body is {accept_partial: true, reason}.
 */
export function AcceptPartial({ taskId }: { taskId: string }) {
  const confirm = useConfirm();
  const { run, busy, error, clearError } = useRun();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<string | null>(null);
  async function submit() {
    setErr(null);
    const r = await run(() => submitPartial(taskId, reason, { confirm, post: (path, body) => post(path, body) }));
    if (!r) return;
    if (r.ok) { setOpen(false); setReason(""); } else if (r.error) setErr(r.error);
  }
  return (
    <>
      <Button aria-expanded={open} disabled={busy} onClick={() => setOpen((v) => !v)}>Accept as partial</Button>
      {open && (
        <>
          <ErrorBanner error={error} onDismiss={clearError} />
          <PartialForm reason={reason} error={err} busy={busy} onReason={setReason} onSubmit={submit} />
        </>
      )}
    </>
  );
}
