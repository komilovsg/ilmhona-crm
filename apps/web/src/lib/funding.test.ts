import assert from "node:assert/strict";
import { test } from "node:test";

import {
  DISCOUNT,
  NOT_PAYING,
  discountBody,
  discountProblem,
  fundingLabel,
  fundingProblem,
  payerBody,
  payerKey,
  payerOptions,
  priced,
  studentFunding,
  studentPercentOf,
  withDonors,
} from "./funding.ts";

test("donors go with «донор» and «смешанный» only", () => {
  assert.equal(withDonors("донор"), true);
  assert.equal(withDonors("смешанный"), true);
  assert.equal(withDonors("платный"), false);
  assert.equal(withDonors("бесплатный"), false);
  assert.equal(fundingProblem("донор", []), "Выберите хотя бы одного донора");
  assert.equal(fundingProblem("донор", ["a"]), null);
  assert.equal(fundingProblem("смешанный", []), null);
  assert.equal(fundingProblem("платный", []), null);
});

test("labels of a cohort and of a student", () => {
  assert.equal(fundingLabel("донор"), "За счёт донора");
  const donors = [{ id: "a", name: "Фонд" }];

  assert.equal(studentFunding("смешанный", "a", donors), "Донор: Фонд");
  assert.equal(studentFunding("смешанный", null, donors), "Платит сам");
  assert.equal(studentFunding("бесплатный", null, donors), "Бесплатно");
});

test("«Бесплатно» is offered in paid and mixed cohorts only, never with a donor", () => {
  assert.equal(priced("платный"), true);
  assert.equal(priced("смешанный"), true);
  assert.equal(priced("бесплатный"), false);
  assert.equal(priced("донор"), false);
  const donors = [{ id: "a", name: "Фонд" }];

  assert.deepEqual(payerOptions("платный", donors), [{ key: NOT_PAYING, label: "Бесплатно" }]);
  assert.deepEqual(payerOptions("смешанный", donors), [
    { key: NOT_PAYING, label: "Бесплатно" },
    { key: "a", label: "Донор: Фонд" },
  ]);
  assert.deepEqual(payerOptions("донор", donors), [{ key: "a", label: "Фонд" }]);
  assert.deepEqual(payerOptions("бесплатный", donors), []);
  assert.deepEqual(payerBody(NOT_PAYING), { donor_id: null, not_paying: true });
  assert.deepEqual(payerBody("a"), { donor_id: "a", not_paying: false });
  assert.deepEqual(payerBody(null), { donor_id: null, not_paying: false });
  assert.equal(payerKey(null, true), NOT_PAYING);
  assert.equal(payerKey("a", false), "a");
  assert.equal(studentFunding("платный", null, donors, true), "Бесплатно");
});

test("«Со скидкой…» is a payer choice of the forms that can set a discount", () => {
  const donors = [{ id: "a", name: "Фонд" }];

  assert.deepEqual(payerOptions("смешанный", donors, true), [
    { key: DISCOUNT, label: "Со скидкой…" },
    { key: NOT_PAYING, label: "Бесплатно" },
    { key: "a", label: "Донор: Фонд" },
  ]);
  assert.deepEqual(payerOptions("донор", donors, true), [{ key: "a", label: "Фонд" }]);
  assert.deepEqual(payerOptions("бесплатный", donors, true), []);
  // the student pays themself, with the discount; any other payer clears it
  assert.deepEqual(payerBody(DISCOUNT), { donor_id: null, not_paying: false });
  assert.deepEqual(discountBody(DISCOUNT, { percent: 50, note: " сотрудник " }), { discount_percent: 50, discount_note: "сотрудник" });
  assert.deepEqual(discountBody(null, { percent: 50, note: "сотрудник" }), { discount_percent: null, discount_note: null });
  assert.deepEqual(discountBody(NOT_PAYING, { percent: 50, note: "x" }), { discount_percent: null, discount_note: null });
  assert.deepEqual(discountBody(DISCOUNT, null), { discount_percent: null, discount_note: null });
  assert.equal(payerKey(null, false, 50), DISCOUNT);
  assert.equal(payerKey(null, false, null), null);
  assert.equal(payerKey(null, true, null), NOT_PAYING);
  assert.equal(payerKey("a", false, null), "a");
  assert.equal(studentFunding("платный", null, donors, false, 50), "Со скидкой");
  assert.equal(studentFunding("платный", null, donors, false, null), "Платит сам");
});

test("a student's discount is 1–99 % with a reason; 100 % is «Бесплатно»", () => {
  assert.equal(studentPercentOf("50"), 50);
  assert.equal(studentPercentOf(" 1 "), 1);
  assert.equal(studentPercentOf("99"), 99);
  for (const bad of ["", "0", "100", "101", "12.5", "-5", "abc"]) assert.equal(studentPercentOf(bad), null, bad);
  assert.equal(discountProblem("50", "сотрудник"), null);
  assert.equal(discountProblem("", ""), null); // nothing typed yet
  assert.equal(discountProblem("100", "сотрудник"), "100 % — это «Бесплатно»: выберите «Бесплатно»");
  assert.equal(discountProblem("0", "сотрудник"), "От 1 до 99");
  assert.equal(discountProblem("50", "  "), "Укажите причину скидки");
});
