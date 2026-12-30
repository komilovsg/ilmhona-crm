// «Сверка»: pending payments grouped by who entered them, confirmed in one batch.

export type ReconcileItem = {
  id: string;
  version: number;
  student_name: string;
  cohort_code: string;
  course_name: string;
  branch_name: string;
  month_no: number;
  amount: string;
  discount_percent: number | null;
  discount_amount: string;
  method: string;
  paid_at: string;
  note: string | null;
  created_at: string;
};

export type ReconcileGroup = { user_id: string | null; user_name: string; count: number; sum: string; items: ReconcileItem[] };
export type ReconcilePage = { groups: ReconcileGroup[]; count: number; sum: string; truncated: boolean };
export type SkipReason = "not_found" | "stale_version" | "already_confirmed" | "enrollment_removed";
export type BatchResult = { confirmed: string[]; skipped: { id: string; reason: SkipReason | string }[]; confirmed_sum: string };

export const SKIP_REASONS: Record<SkipReason, string> = {
  not_found: "оплата не найдена или удалена",
  stale_version: "оплату изменили — проверьте заново",
  already_confirmed: "уже подтверждена",
  enrollment_removed: "студент удалён из потока",
};

export function skipReason(reason: string): string {
  return SKIP_REASONS[reason as SkipReason] ?? "не удалось подтвердить";
}

/** A sum of money strings in cents, so 0.1 + 0.2 stays 0.30. */
export function sumAmounts(amounts: string[]): string {
  const cents = amounts.reduce((acc, a) => acc + Math.round(Number(a) * 100), 0);

  return (cents / 100).toFixed(2);
}

/** «3 оплаты» */
export function paymentsCount(n: number): string {
  const mod10 = n % 10;
  const mod100 = n % 100;
  const word = mod10 === 1 && mod100 !== 11 ? "оплата" : mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14) ? "оплаты" : "оплат";

  return `${n} ${word}`;
}

/** The ids and versions of the picked rows, in the order of the screen. */
export function pickedItems(groups: ReconcileGroup[], picked: Set<string>): ReconcileItem[] {
  return groups.flatMap((g) => g.items.filter((i) => picked.has(i.id)));
}
