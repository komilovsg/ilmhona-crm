// Who pays for a cohort's students (pure: unit-tested with node --test).

export type FundingKind = "платный" | "бесплатный" | "донор" | "смешанный";

export const FUNDINGS: { key: FundingKind; label: string }[] = [
  { key: "платный", label: "Платный" },
  { key: "бесплатный", label: "Бесплатный" },
  { key: "донор", label: "За счёт донора" },
  { key: "смешанный", label: "Смешанный" },
];

/** «донор» needs donors, «смешанный» may have them; «платный» and «бесплатный» take none. */
export function withDonors(funding: string): boolean {
  return funding === "донор" || funding === "смешанный";
}

/** «Бесплатно» and «Со скидкой» are choices of the cohorts where students pay: «платный» and «смешанный». */
export function priced(funding: string): boolean {
  return funding === "платный" || funding === "смешанный";
}

export const NOT_PAYING = "__not_paying__";
export const NOT_PAYING_LABEL = "Бесплатно";
export const DISCOUNT = "__discount__";
export const DISCOUNT_LABEL = "Со скидкой…";

/** A student's standing discount: the percent (1–99) and its reason. */
export type StudentDiscount = { percent: number; note: string };

/**
 * The choices of who pays for one student besides «Платит сам» (null): «Со скидкой…» (only where
 * `discount` is asked for: the forms that can set one), «Бесплатно» and the donors.
 */
export function payerOptions(
  funding: string,
  donors: { id: string; name: string }[],
  discount = false,
): { key: string; label: string }[] {
  return [
    ...(priced(funding) && discount ? [{ key: DISCOUNT, label: DISCOUNT_LABEL }] : []),
    ...(priced(funding) ? [{ key: NOT_PAYING, label: NOT_PAYING_LABEL }] : []),
    ...(withDonors(funding) ? donors.map((d) => ({ key: d.id, label: funding === "донор" ? d.name : `Донор: ${d.name}` })) : []),
  ];
}

/** The chosen payer (null = «Платит сам») as request fields. */
export function payerBody(key: string | null): { donor_id: string | null; not_paying: boolean } {
  return { donor_id: key === NOT_PAYING || key === DISCOUNT ? null : key, not_paying: key === NOT_PAYING };
}

/** The standing discount as request fields: only «Со скидкой» carries one, any other payer clears it. */
export function discountBody(
  key: string | null,
  discount: StudentDiscount | null,
): { discount_percent: number | null; discount_note: string | null } {
  const on = key === DISCOUNT && discount !== null;

  return { discount_percent: on ? discount.percent : null, discount_note: on ? discount.note.trim() : null };
}

/** The payer choice of an enrollment (null = «Платит сам»). */
export function payerKey(donorId: string | null, notPaying: boolean, discountPercent: number | null = null): string | null {
  if (notPaying) return NOT_PAYING;

  return donorId ?? (discountPercent ? DISCOUNT : null);
}

/** A discount percent typed for a student: a whole number 1–99 (100 is «Бесплатно»), else null. */
export function studentPercentOf(text: string): number | null {
  const t = text.trim();

  if (!/^\d{1,2}$/.test(t)) return null;
  const n = Number(t);

  return n >= 1 ? n : null;
}

/** The discount form's problem, or null: «100 % — это «Бесплатно»», a missing reason. */
export function discountProblem(percentText: string, note: string): string | null {
  const t = percentText.trim();

  if (t === "100") return "100 % — это «Бесплатно»: выберите «Бесплатно»";
  if (t !== "" && studentPercentOf(t) === null) return "От 1 до 99";
  if (t !== "" && note.trim() === "") return "Укажите причину скидки";

  return null;
}

export function fundingLabel(funding: string): string {
  return FUNDINGS.find((f) => f.key === funding)?.label ?? funding;
}

/** How one student is paid for: «Донор: X», «Бесплатно», «Со скидкой», «Платит сам». */
export function studentFunding(
  funding: string,
  donorId: string | null,
  donors: { id: string; name: string }[],
  notPaying = false,
  discountPercent: number | null = null,
): string {
  if (notPaying) return NOT_PAYING_LABEL;
  if (donorId) return `Донор: ${donors.find((d) => d.id === donorId)?.name ?? "—"}`;
  if (funding === "бесплатный") return "Бесплатно";

  return discountPercent ? "Со скидкой" : "Платит сам";
}

/** The form's problem with the chosen funding, or null. */
export function fundingProblem(funding: string, donorIds: string[]): string | null {
  if (funding === "донор" && donorIds.length === 0) return "Выберите хотя бы одного донора";

  return null;
}
