const number = new Intl.NumberFormat("en-MY", { maximumFractionDigits: 2 });
const currency = new Intl.NumberFormat("en-MY", { style: "currency", currency: "MYR" });

export const sectionTitles = {
  materials: ["Materials", "Inventory, dated requirements and purchase coverage."],
  jobs: ["Jobs", "Open work, routed progress and today’s station sequence."],
  machines: ["Machines", "Verified capacity for today and the next working days."],
  changes: ["Changes", "Inbox evidence, plan differences and approval decisions."],
} as const;

export type Section = keyof typeof sectionTitles;

export const statusLabels: Record<string, [string, string]> = {
  ready: ["Draft · awaiting approval", "warning"],
  advisory: ["Advisory draft", "neutral"],
  rejected: ["Rejected draft", "danger"],
  submitting: ["Approved · submitting", "positive"],
  commit_uncertain: ["Submission unconfirmed", "danger"],
  refreshing: ["Replanning", "neutral"],
  unavailable: ["Planner unavailable", "danger"],
  finished: ["Run finished", "positive"],
};

export const outcomeLabels: Record<string, string> = {
  pending: "Awaiting simulator response", queued: "Accepted · queued for close",
  executed: "Accepted · executed", stale: "Stale · no submission",
  already_submitted: "Auto slot already filled", upstream_rejected: "Simulator did not accept",
  uncertain: "Unconfirmed", not_sent: "Not sent",
  slot_occupied_unconfirmed: "Auto slot filled · write unconfirmed",
  day_advanced_unconfirmed: "Day advanced · write unconfirmed",
  operator_confirmed_not_applied: "Verified by operator as not applied", reset: "Simulator reset",
};

export const labelDay = (day: number | null | undefined) => (day == null ? "—" : `Day ${day}`);
export const fmt = (value: number | null | undefined) => (value == null ? "—" : number.format(value));
export const money = (value: number) => currency.format(value);
export const revisionLabel = (value: string | null | undefined) => (value ? value.slice(0, 8) : "—");
export const titleCase = (value: string) => value.charAt(0).toUpperCase() + value.slice(1).replaceAll("_", " ");
export const outcomeLabel = (value: string) => outcomeLabels[value] || titleCase(value);
export const fmtChange = (change: unknown, unit?: string) =>
  typeof change === "number" ? fmt(change) + (unit ? ` ${unit}` : "") : (change as string) || "—";
