import { dayMonth, formatPrice } from "./education.ts";
import type { DebtorGroup, DebtorRow, Followup, WorkState } from "./money-types.ts";
import type { Tone } from "./sales.ts";

/** Debtors tab filters, the same words the API takes. */
export const COHORT_STATES = [
  { key: "active", label: "Активные" },
  { key: "done", label: "Завершённые" },
  { key: "all", label: "Все" },
] as const;

export const WORK_FILTERS = [
  { key: "none", label: "Не связывались" },
  { key: "promised", label: "Обещал оплатить" },
  { key: "unreachable", label: "Не дозвонились" },
  { key: "overdue", label: "Просрочил обещание" },
] as const;

export const FOLLOWUP_RESULTS = ["дозвонился", "не ответил", "обещал оплатить", "отказался", "другое"] as const;

function plural(n: number, one: string, few: string, many: string): string {
  const m = Math.abs(n) % 100;
  const d = m % 10;

  if (m > 10 && m < 20) return many;
  if (d === 1) return one;

  return d >= 2 && d <= 4 ? few : many;
}

/** «Должников 12 · общий долг 8 400 TJS · в 3 потоках» */
export function debtorsSummary(total: number, debt: string | number, cohorts: number): string {
  return `Должников ${total} · общий долг ${formatPrice(debt)} · в ${cohorts} ${plural(cohorts, "потоке", "потоках", "потоках")}`;
}

/** «G-265 · Python · Алиев · должников 5 · долг 3 250 TJS» */
export function groupTitle(g: DebtorGroup): string {
  return [g.cohort_code, g.course_name, g.instructor_name, `должников ${g.debtors}`, `долг ${formatPrice(g.debt)}`].filter(Boolean).join(" · ");
}

/** The rows of one page cut into their cohorts' blocks (the API sends them grouped, biggest group first). */
export function blocks(items: DebtorRow[], groups: DebtorGroup[]): { group: DebtorGroup; rows: DebtorRow[] }[] {
  const byId = new Map(groups.map((g) => [g.cohort_id, g]));
  const out: { group: DebtorGroup; rows: DebtorRow[] }[] = [];

  for (const row of items) {
    const last = out[out.length - 1];

    if (last && last.group.cohort_id === row.cohort_id) last.rows.push(row);
    else {
      const group = byId.get(row.cohort_id);

      if (group) out.push({ group, rows: [row] });
    }
  }

  return out;
}

/** The chip of a debtor's latest contact: «обещал до 15.12», red «просрочил обещание», … */
export function followupChip(followup: Followup | null, state: WorkState): { text: string; tone: Tone } | null {
  if (!followup) return null;
  if (state === "overdue") return { text: "просрочил обещание", tone: "danger" };
  if (followup.result === "обещал оплатить" && followup.promised_date) return { text: `обещал до ${dayMonth(followup.promised_date)}`, tone: "warning" };
  if (followup.result === "не ответил") return { text: "не дозвонились", tone: "default" };

  return { text: followup.result, tone: "default" };
}

/** The month «Внести оплату» opens on: the first one that is really unpaid (not just awaiting confirmation). */
export function firstUnpaidMonth(due: { month_no: number; awaiting?: boolean }[] | undefined): number | null {
  return (due ?? []).find((d) => !d.awaiting)?.month_no ?? null;
}

/** What the debtors tab sends to the list and to the Excel: one set of params. */
export function debtorParams(f: { q: string; branch: string | null; cohort: string | null; state: string; work: string }) {
  return {
    q: f.q.trim() || undefined,
    branch_id: f.branch ?? undefined,
    cohort_id: f.cohort ?? undefined,
    state: f.state === "active" ? undefined : f.state,
    work: f.work === "all" ? undefined : f.work,
  };
}
