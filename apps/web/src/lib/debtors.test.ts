import assert from "node:assert/strict";
import { test } from "node:test";

import { blocks, debtorParams, debtorsSummary, firstUnpaidMonth, followupChip, groupTitle } from "./debtors.ts";
import type { DebtorGroup, DebtorRow, Followup } from "./money-types.ts";

const group = (id: string, code: string, debtors: number, debt: string): DebtorGroup => ({
  cohort_id: id,
  cohort_code: code,
  course_name: "Python",
  branch_name: "Душанбе",
  instructor_name: "Алиев",
  debtors,
  debt,
});
const row = (cohort: string, name: string) => ({ cohort_id: cohort, student_name: name }) as DebtorRow;
const followup = (result: Followup["result"], promised: string | null = null) =>
  ({ id: "1", at: "2026-12-01T10:00:00Z", user_name: "Анна", result, promised_date: promised, note: null }) as Followup;

test("summary line and group title", () => {
  assert.equal(debtorsSummary(12, "8400.00", 3), "Должников 12 · общий долг 8 400 TJS · в 3 потоках");
  assert.equal(debtorsSummary(1, "100", 1), "Должников 1 · общий долг 100 TJS · в 1 потоке");
  assert.equal(groupTitle(group("a", "G-265", 5, "3250")), "G-265 · Python · Алиев · должников 5 · долг 3 250 TJS");
  assert.equal(groupTitle({ ...group("a", "G-1", 1, "10"), instructor_name: null }), "G-1 · Python · должников 1 · долг 10 TJS");
});

test("a page of rows is cut into blocks in the order sent; a row of an unknown group is dropped", () => {
  const groups = [group("a", "G-2", 3, "900"), group("b", "G-1", 1, "100")];
  const out = blocks([row("a", "x"), row("a", "y"), row("b", "z"), row("c", "w")], groups);

  assert.deepEqual(out.map((b) => [b.group.cohort_code, b.rows.map((r) => r.student_name)]), [["G-2", ["x", "y"]], ["G-1", ["z"]]]);
});

test("follow-up chip: promise date, overdue promise in red, no answer, nothing", () => {
  assert.equal(followupChip(null, "none"), null);
  assert.deepEqual(followupChip(followup("обещал оплатить", "2026-12-15"), "promised"), { text: "обещал до 15.12", tone: "warning" });
  assert.deepEqual(followupChip(followup("обещал оплатить", "2026-12-01"), "overdue"), { text: "просрочил обещание", tone: "danger" });
  assert.deepEqual(followupChip(followup("не ответил"), "unreachable"), { text: "не дозвонились", tone: "default" });
  assert.deepEqual(followupChip(followup("отказался"), "other"), { text: "отказался", tone: "default" });
});

test("pay opens on the first month that is really unpaid", () => {
  assert.equal(firstUnpaidMonth([{ month_no: 2, awaiting: true }, { month_no: 3 }]), 3);
  assert.equal(firstUnpaidMonth([{ month_no: 2, awaiting: true }]), null);
  assert.equal(firstUnpaidMonth(undefined), null);
});

test("params: defaults are not sent", () => {
  const base = { q: " ", branch: null, cohort: null, state: "active", work: "all" };

  assert.deepEqual(debtorParams(base), { q: undefined, branch_id: undefined, cohort_id: undefined, state: undefined, work: undefined });
  assert.deepEqual(debtorParams({ ...base, q: "ali", cohort: "c1", state: "all", work: "overdue" }), {
    q: "ali",
    branch_id: undefined,
    cohort_id: "c1",
    state: "all",
    work: "overdue",
  });
});
