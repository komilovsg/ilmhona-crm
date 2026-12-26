import assert from "node:assert/strict";
import { test } from "node:test";

import { isNewYearSeason, newYearGreeting } from "./season.ts";

test("new year season runs 15 December to 14 January inclusive", () => {
  assert.equal(isNewYearSeason(new Date(2026, 11, 14, 23, 59)), false);
  assert.equal(isNewYearSeason(new Date(2026, 11, 15)), true);
  assert.equal(isNewYearSeason(new Date(2026, 11, 31)), true);
  assert.equal(isNewYearSeason(new Date(2027, 0, 14, 23, 59)), true);
  assert.equal(isNewYearSeason(new Date(2027, 0, 15)), false);
  assert.equal(isNewYearSeason(new Date(2027, 6, 1)), false);
});

test("greeting names the coming year before 1 January and the current one after", () => {
  assert.equal(newYearGreeting(new Date(2026, 11, 27)), "С Наступающим 2027!");
  assert.equal(newYearGreeting(new Date(2027, 0, 1)), "С Новым 2027 годом!");
});
