// The month of a payment: is it paid, who paid it, who is paying it right now (pure, no imports:
// unit-tested with node --test). The API rule: a month takes payments (pending + confirmed) up to
// the student's month price (the cohort's price minus the student's standing discount);
// `GET /payments/month` tells the form what is entered and who holds the month.

type Money = string | number;

export type MonthPayment = {
  id: string;
  amount: Money;
  method: string;
  paid_at: string;
  status: string;
  discount_percent?: number | null;
  discount_amount?: Money;
  created_by: string | null;
  created_at: string;
};

/** `GET /payments/month` (and `POST /payments/month/hold`, plus `acquired`). */
export type MonthStatus = {
  enrollment_id: string;
  month_no: number;
  /** The student's month price: the cohort's (`cohort_price`) minus their standing discount. */
  price: Money;
  cohort_price?: Money;
  /** The student's standing discount, null without one. */
  student_discount_percent?: number | null;
  /** Full by a discount alone, no money («Бесплатно»). */
  free?: boolean;
  /** The money entered (pending + confirmed); `discount` is what the month's discount takes off. */
  paid: Money;
  discount?: Money;
  /** The percent of the month's discount (one per month), null without one. */
  discount_percent?: number | null;
  /** price − paid − discount. */
  remaining: Money;
  /** Above the price (old-system data, no cap then); remaining is 0 then, never negative. */
  overpaid?: Money;
  full: boolean;
  payments: MonthPayment[];
  held_by: { id: string; name: string } | null;
  until: string | null;
  mine: boolean;
  acquired?: boolean;
};

/** One month of an enrollment as the money endpoints give it (`month_states`). */
export type MonthState = {
  month_no: number;
  /** The money entered; `discount` is what the month's discount takes off its price. */
  paid: Money;
  discount?: Money;
  pending: Money;
  price: Money;
  remaining: Money;
  overpaid?: Money;
  state: "не оплачен" | "частично" | "оплачен";
  /** «оплачен» only because of pending payments: the debt (confirmed only) still counts it. */
  awaiting?: boolean;
  /** The month has begun (false: «не наступил»). */
  started?: boolean;
  /** A month past the cohort's count that holds a payment («вне графика»): never owed. */
  extra?: boolean;
  /** «оплачен» by a discount alone, no money: reads «Бесплатно». */
  free?: boolean;
};

export type DueMonth = { month_no: number; remaining: Money; awaiting?: boolean };

/** The chip a month gets: оплачен / ожидает / не оплачен (began, not covered) / не наступил / вне графика. */
export type MonthKind = "paid" | "awaiting" | "unpaid" | "future" | "extra";

export function monthKind(s: Pick<MonthState, "state" | "awaiting" | "started" | "extra">): MonthKind {
  if (s.extra) return "extra";
  if (s.awaiting) return "awaiting";
  if (s.state === "оплачен") return "paid";

  return s.started === false ? "future" : "unpaid";
}

/** The months the payment form offers: the cohort's, and the edited payment's own month when it is past them. */
export function monthChoices(months: number, own: number | null = null): number[] {
  const list = Array.from({ length: months }, (_, i) => i + 1);

  return own !== null && own > months ? [...list, own] : list;
}

/** A payment's month is one of the cohort's, or the month the edited payment already has. */
export function monthAllowed(month: number | null, months: number, own: number | null = null): boolean {
  return month !== null && Number.isInteger(month) && month >= 1 && (month <= months || month === own);
}

/** First month that still takes a payment; null when every month is full. */
export function defaultMonth(months: number, fullMonths: number[]): number | null {
  for (let m = 1; m <= months; m++) if (!fullMonths.includes(m)) return m;

  return null;
}

/** The next month after `month` that still takes a payment (else the first one before it). */
export function nextOpenMonth(months: number, fullMonths: number[], month: number): number | null {
  const full = [...fullMonths, month];

  for (let m = month + 1; m <= months; m++) if (!full.includes(m)) return m;

  return defaultMonth(months, full);
}

/** «700 TJS», «3 450,50 TJS». */
export function tjs(value: Money): string {
  const n = Number(value);
  const fraction = Number.isInteger(n) ? 0 : 2;

  return `${new Intl.NumberFormat("ru-RU", { minimumFractionDigits: fraction, maximumFractionDigits: 2 }).format(n)} TJS`.replace(
    /[  ]/g,
    " ",
  );
}

const WHEN = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Asia/Dushanbe",
  day: "2-digit",
  month: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

/** «21.10 в 13:39» (Asia/Dushanbe). */
export function whenText(iso: string): string {
  const parts = Object.fromEntries(WHEN.formatToParts(new Date(iso)).map((p) => [p.type, p.value]));

  return `${parts.day}.${parts.month} в ${parts.hour}:${parts.minute}`;
}

export function statusText(status: string): string {
  return status === "ожидает" ? "ожидает подтверждения" : status;
}

function who(p: MonthPayment): string {
  return `${p.created_by ?? "импорт"}, ${whenText(p.created_at)} (${statusText(p.status)})`;
}

/** «700 TJS — Курбонзода К., 21.10 в 13:39 (ожидает подтверждения)»; several payments: each one. */
export function paymentsText(paid: Money, payments: MonthPayment[]): string {
  if (payments.length === 1) return `${tjs(paid)} — ${who(payments[0])}`;

  return `${tjs(paid)}${payments.length ? ` (${payments.map((p) => `${tjs(p.amount)} — ${who(p)}`).join("; ")})` : ""}`;
}

/** «Месяц 2 уже оплачен: 700 TJS — Курбонзода К., 21.10 в 13:39 (ожидает подтверждения)». */
export function paidText(s: { month_no: number; paid: Money; overpaid?: Money; payments: MonthPayment[] }): string {
  const over = Number(s.overpaid ?? 0) > 0 ? ` (переплата ${tjs(s.overpaid ?? 0)})` : "";

  return `Месяц ${s.month_no} уже оплачен${over}: ${paymentsText(s.paid, s.payments)}`;
}

export function holdText(name: string, month: number): string {
  return `${name} сейчас вносит оплату за месяц ${month}`;
}

/** The text of a 409 of the month rule (null for any other error). */
export function monthConflictText(error: unknown): string | null {
  const e = error as { code?: string; params?: Record<string, unknown> } | null;
  const p = e?.params as { month_no: number; paid: Money; remaining: Money; payments: MonthPayment[] } | undefined;

  if (!e || !p) return null;
  if (e.code === "month_already_paid") return paidText(p);
  if (e.code === "month_overpaid")
    return `За месяц ${p.month_no} осталось оплатить ${tjs(p.remaining)}. Уже внесено: ${paymentsText(p.paid, p.payments)}`;

  return null;
}

/** «не оплачен» · «частично: 200 из 500 TJS» · «оплачен» · «бесплатно» · «переплата 200 TJS». */
export function monthStateLabel(
  s: Pick<MonthState, "state" | "paid" | "price" | "overpaid"> &
    Partial<Pick<MonthState, "awaiting" | "started" | "discount" | "extra" | "free">>,
): string {
  if (s.extra) return `вне графика: ${tjs(s.paid)}`;
  if (s.awaiting) return "ожидает подтверждения";
  if (s.free && s.state === "оплачен") return "бесплатно";
  if (monthKind(s) === "future") return "не наступил";
  if (Number(s.overpaid ?? 0) > 0) return `переплата ${tjs(s.overpaid ?? 0)}`;
  if (s.state === "частично") return `частично: ${tjs(s.paid).replace(" TJS", "")} из ${tjs(toPay(s))}`;

  return s.state;
}

/**
 * «1 из 4» — months оплачен by the same definition as the cap (pending + confirmed ≥ price);
 * «(1 ожидает подтверждения)» when some of them are covered by pending payments.
 */
export function paidCountLabel(states: Pick<MonthState, "state" | "pending" | "extra">[], months: number): string {
  const paid = states.filter((s) => s.state === "оплачен" && !s.extra);
  const waiting = paid.filter((s) => Number(s.pending) > 0).length;

  return `${paid.length} из ${months}${waiting ? ` (${waiting} ожидает подтверждения)` : ""}`;
}

/** The month picker's label: «2-й», «2-й · оплачен», «2-й · частично: 200 из 500 TJS · ожидает». */
export function monthOptionLabel(
  month: number,
  state: (Pick<MonthState, "state" | "paid" | "price" | "pending" | "overpaid"> & Pick<Partial<MonthState>, "discount" | "extra" | "free">) | undefined,
  months?: number,
): string {
  if (state?.extra || (months !== undefined && month > months)) return `${month} (вне графика)`;
  if (!state || state.state === "не оплачен") return `${month}-й`;

  // short enough for a 390 px phone: «3-й · 50,50 / 350 · ожидает»
  const text =
    state.state === "частично" && !(Number(state.overpaid ?? 0) > 0)
      ? `${tjs(state.paid).replace(" TJS", "")} / ${tjs(toPay(state)).replace(" TJS", "")}`
      : monthStateLabel({ ...state, awaiting: false });

  return `${month}-й · ${text}${Number(state.pending) > 0 ? " · ожидает" : ""}`;
}

/** What the month costs after its discount (the price without one). */
function toPay(s: { price: Money; discount?: Money }): number {
  return Number(s.price) - Number(s.discount ?? 0);
}

/**
 * The discount `percent` takes off the month's `price`, the server's rule: cents, rounded half up
 * (20 % of 500 = 100). 0 when the percent is not a whole number 1–100.
 */
export function discountOf(price: Money, percent: number): number {
  if (!Number.isInteger(percent) || percent < 1 || percent > 100) return 0;
  const cents = Math.round(Number(price) * 100);

  return Math.round((cents * percent) / 100) / 100;
}

/** A discount percent typed in the form: a whole number 1–100, else null. */
export function percentOf(text: string): number | null {
  const t = text.trim();

  if (!/^\d{1,3}$/.test(t)) return null;
  const n = Number(t);

  return n >= 1 && n <= 100 ? n : null;
}

/**
 * The discount a payment gets, the server's rule: `percent` of the month's price, never more than
 * what is left of the month (100 % of 800 with 1 entered = 799).
 */
export function cappedDiscount(price: Money, remaining: Money, percent: number): number {
  return Math.min(discountOf(price, percent), Math.max(Number(remaining), 0));
}

/** «Скидка студента 50 %: 400 TJS/мес» — the standing discount and the month price it leaves; null without one. */
export function studentDiscountLine(percent: number | null | undefined, price: Money): string | null {
  return percent ? `Скидка студента ${percent} %: ${tjs(price)}/мес` : null;
}

/** «Скидка 50 % · 400 TJS/мес» under a student's payer; null without a discount. */
export function studentDiscountText(percent: number | null | undefined, price: Money): string | null {
  return percent ? `Скидка ${percent} % · ${tjs(price)}/мес` : null;
}

/** The student's month price with a standing discount of `percent` (the server's rounding). */
export function discountedPrice(price: Money, percent: number): number {
  return Math.round(Number(price) * 100 - discountOf(price, percent) * 100) / 100;
}

/**
 * The form's live line: «Цена месяца 500 TJS − 100 TJS (20%) = к оплате 400 TJS»; when part of the
 * month is paid already: «Остаток месяца 300 TJS − 100 TJS (20%) = к оплате 200 TJS». The discount
 * is capped at what is left: «Остаток месяца 799 TJS − 799 TJS (100%) = к оплате 0 TJS».
 */
export function discountLine(price: Money, remaining: Money, percent: number): string {
  const off = cappedDiscount(price, remaining, percent);
  const base = Number(remaining) < Number(price) ? `Остаток месяца ${tjs(remaining)}` : `Цена месяца ${tjs(price)}`;

  return `${base} − ${tjs(off)} (${percent}%) = к оплате ${tjs(Math.max(Number(remaining) - off, 0))}`;
}

/** «20% · 100 TJS» for a payment with a discount, null without one. */
export function discountText(p: { discount_percent?: number | null; discount_amount?: Money }): string | null {
  return p.discount_percent ? `${p.discount_percent}% · ${tjs(p.discount_amount ?? 0)}` : null;
}

/** Amount of a partial payment: more than 0 and not more than what the month still needs. */
export function partialAmountOk(amount: string, remaining: Money): boolean {
  const n = Number(amount);

  return amount.trim() !== "" && Number.isFinite(n) && n > 0 && n <= Number(remaining);
}

/** «2: 300 TJS, 3: 500 TJS» — what is left of each started month (debtors). */
export function dueText(due: { month_no: number; remaining: Money }[]): string {
  return due.map((d) => `${d.month_no}: ${tjs(d.remaining)}`).join(", ");
}

function monthsText(months: number[]): string {
  const names = months.map((m) => `${m}-й`);

  return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} и ${names[names.length - 1]}`;
}

/**
 * Debtor card wording, one line per kind: «Не оплачены 1-й и 3-й мес. · по 600 TJS» (equal amounts grouped),
 * «Не оплачены: 1-й — 600, 3-й — 400» (different amounts), «Ожидает подтверждения: 2-й мес. · 500 TJS».
 */
export function debtLines(due: DueMonth[]): string[] {
  const unpaid = due.filter((d) => !d.awaiting);
  const waiting = due.filter((d) => d.awaiting);
  const lines: string[] = [];
  const sum = (rows: DueMonth[]) => {
    const amounts = new Set(rows.map((d) => Number(d.remaining)));

    return amounts.size === 1 ? tjs(rows[0].remaining) : null;
  };

  if (unpaid.length) {
    const same = sum(unpaid);

    lines.push(
      same
        ? `${unpaid.length > 1 ? "Не оплачены" : "Не оплачен"} ${monthsText(unpaid.map((d) => d.month_no))} мес. · ${unpaid.length > 1 ? "по " : ""}${same}`
        : `Не оплачены: ${unpaid.map((d) => `${d.month_no}-й — ${tjs(d.remaining).replace(" TJS", "")}`).join(", ")} TJS`,
    );
  }
  if (waiting.length) {
    const same = sum(waiting);

    lines.push(
      `Ожидает подтверждения: ${same ? `${monthsText(waiting.map((d) => d.month_no))} мес. · ${waiting.length > 1 ? "по " : ""}${same}` : `${waiting.map((d) => `${d.month_no}-й — ${tjs(d.remaining).replace(" TJS", "")}`).join(", ")} TJS`}`,
    );
  }

  return lines;
}
