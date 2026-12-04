import { gateText, type gateRounds } from "../../lib/work";

/** "N rounds, M failed (max 3). Latest: …" for the Work detail Gate card. The wording comes from gateText. */
export function GateSummary({ gate }: { gate: ReturnType<typeof gateRounds> }) {
  const latest = gateText(gate).text.replace(/^Gate /, "");
  return <p>{gate.rounds} round{gate.rounds > 1 ? "s" : ""}, {gate.failed} failed (max {gate.max}). Latest: {latest}.</p>;
}
