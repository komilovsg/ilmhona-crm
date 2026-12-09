// API shapes of the money screens (stage 2).
import type { DueMonth, MonthState } from "./payment-month";
import type { Paged } from "./types";

/** Amounts arrive as strings («500.00») from lists and as numbers inside a 409's `current`. */
export type Money = string | number;

export type PaymentRow = {
  id: string;
  version: number;
  enrollment_id: string;
  student_id: string;
  student_name: string;
  phone: string | null;
  cohort_id: string;
  cohort_code: string;
  course_name: string;
  branch_id: string;
  branch_name: string;
  month_no: number;
  amount: Money;
  method: string;
  paid_at: string;
  status: string;
  confirmed_by_name: string | null;
  confirmed_at: string | null;
  note: string | null;
  /** «Со скидкой»: percent of the month's price and what it took off (server-computed). */
  discount_percent: number | null;
  discount_amount: Money;
  created_at: string;
};

export type PaymentTotals = {
  confirmed: Money;
  pending: Money;
  confirmed_discount: Money;
  pending_discount: Money;
  confirmed_count: number;
  pending_count: number;
  count: number;
};

export type PaymentsPage = Paged<PaymentRow> & { summary: PaymentTotals };

export type DebtorRow = {
  enrollment_id: string;
  student_id: string;
  student_name: string;
  phone: string | null;
  cohort_id: string;
  cohort_code: string;
  course_name: string;
  branch_name: string;
  /** The student's month price (after their standing discount `discount_percent`). */
  price_month: Money;
  discount_percent?: number | null;
  months: number;
  paid: Money;
  paid_months: number[];
  expected: Money;
  debt: Money;
  month_states: MonthState[];
  /** Started months not covered yet and what is left of each. */
  due_months: DueMonth[];
  instructor_name: string | null;
  /** The newest contact with this debtor, if any. */
  followup: Followup | null;
  work_state: WorkState;
};

export type FollowupResult = "дозвонился" | "не ответил" | "обещал оплатить" | "отказался" | "другое";

export type Followup = {
  id: string;
  at: string;
  user_name: string | null;
  result: FollowupResult;
  promised_date: string | null;
  note: string | null;
};

/** none = never contacted; other = contacted, nothing pending. */
export type WorkState = "none" | "promised" | "unreachable" | "overdue" | "other";

export type DebtorGroup = {
  cohort_id: string;
  cohort_code: string;
  course_name: string;
  branch_name: string;
  instructor_name: string | null;
  debtors: number;
  debt: Money;
};

export type DebtorsPage = Paged<DebtorRow> & { total_debt: Money; groups: DebtorGroup[] };

/** What the payment form picks from: a live enrollment with its price, months and what is paid. */
export type EnrollmentOption = {
  enrollment_id: string;
  student_name: string;
  phone: string | null;
  cohort_id: string;
  cohort_code: string;
  course_name: string;
  /** The student's month price (after their standing discount); `cohort_price_month` is the cohort's. */
  price_month: Money;
  cohort_price_month?: Money;
  /** The student's standing discount, null without one. */
  discount_percent?: number | null;
  months: number;
  next_month: number;
  /** Months whose pending + confirmed payments reach the price: they take no more payments. */
  full_months: number[];
  /** The discount percent of the enrollment's latest payment: the form's «Со скидкой» default. */
  last_discount_percent: number | null;
  paid: Money;
  paid_months: number[];
  expected: Money;
  debt: Money;
  month_states: MonthState[];
};

export type CohortPayments = {
  cohort_id: string;
  months: number;
  price_month: Money;
  enrolled: number;
  /** Enrolled students with a confirmed payment (#5: never more than `enrolled`). */
  payers: number;
  items: { enrollment_id: string; paid: Money; paid_months: number[]; expected: Money; debt: Money; month_states: MonthState[] }[];
};

/** `GET /payments/enrollment/{id}`: one enrollment's money (the student's card). */
export type EnrollmentPayments = {
  enrollment_id: string;
  months: number;
  /** The student's month price (after their standing discount); `cohort_price_month` is the cohort's. */
  price_month: Money;
  cohort_price_month?: Money;
  discount_percent?: number | null;
  discount_note?: string | null;
  paid: Money;
  paid_months: number[];
  expected: Money;
  debt: Money;
  month_states: MonthState[];
  due_months: DueMonth[];
};

export type InstructorCard = {
  id: string;
  version: number;
  full_name: string;
  phone: string | null;
  branch_id: string | null;
  branch_name: string | null;
  is_active: boolean;
  default_rate: Money;
  cohorts: number;
  active_cohorts: number;
  students: number;
  income: Money;
  paid_out: Money;
  has_signature: boolean;
};

export type InstructorDetail = InstructorCard & {
  cohorts_list: {
    id: string;
    version: number;
    code: string;
    course_name: string;
    status: string;
    start_date: string;
    end_date: string;
    rate: Money;
    students: number;
    income: Money;
  }[];
};

export type PayoutInfo = { id: string; version: number; amount: Money; paid_at: string; method: string; note: string | null };

export type SalaryRow = {
  instructor_id: string;
  instructor_name: string;
  cohort_id: string;
  cohort_version: number;
  cohort_code: string;
  course_name: string;
  branch_id: string;
  branch_name: string | null;
  /** First day of the month, `YYYY-MM-01`. */
  period: string;
  /** A payout stored for a month that is not in the cohort's schedule («вне графика»): rate 0. */
  extra?: boolean;
  rate: Money;
  paid: Money;
  due: Money;
  state: string;
  payout: PayoutInfo | null;
};

export type SalarySummary = {
  month: string;
  fund_month: Money;
  total_schedule: Money;
  paid_total: Money;
  paid_month: Money;
  due_month: Money;
  overdue: Money;
};

export type SalaryData = { summary: SalarySummary; items: SalaryRow[]; total: number };

export type PayoutRow = {
  id: string;
  version: number;
  instructor_id: string;
  instructor_name: string;
  cohort_id: string;
  cohort_code: string;
  course_name: string;
  branch_name: string;
  period: string;
  amount: Money;
  rate: Money;
  paid_at: string;
  method: string;
  note: string | null;
};

export type PayoutsPage = Paged<PayoutRow> & { sum: Money };
