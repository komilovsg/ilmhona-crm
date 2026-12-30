import assert from "node:assert/strict";
import { test } from "node:test";

import { paymentsCount, pickedItems, skipReason, sumAmounts, type ReconcileGroup } from "./reconcile.ts";

test("sums money in cents", () => {
  assert.equal(sumAmounts(["0.10", "0.20"]), "0.30");
  assert.equal(sumAmounts([]), "0.00");
  assert.equal(sumAmounts(["500.00", "250.50"]), "750.50");
});

test("counts payments in Russian", () => {
  assert.equal(paymentsCount(1), "1 оплата");
  assert.equal(paymentsCount(3), "3 оплаты");
  assert.equal(paymentsCount(5), "5 оплат");
  assert.equal(paymentsCount(11), "11 оплат");
  assert.equal(paymentsCount(22), "22 оплаты");
});

test("skip reasons read as Russian, unknown ones too", () => {
  assert.equal(skipReason("already_confirmed"), "уже подтверждена");
  assert.equal(skipReason("whatever"), "не удалось подтвердить");
});

test("picked rows keep the screen order", () => {
  const item = (id: string) => ({ id, version: 1 }) as ReconcileGroup["items"][number];
  const groups = [
    { user_id: "a", user_name: "A", count: 2, sum: "0", items: [item("1"), item("2")] },
    { user_id: null, user_name: "Не указано", count: 1, sum: "0", items: [item("3")] },
  ];

  assert.deepEqual(
    pickedItems(groups, new Set(["3", "1"])).map((i) => i.id),
    ["1", "3"],
  );
});
