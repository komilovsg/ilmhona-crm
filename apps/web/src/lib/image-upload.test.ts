import assert from "node:assert/strict";
import { test } from "node:test";

import { fitSize } from "./image-upload.ts";
import { errorText } from "./api-errors.ts";

test("the longest side is brought down to the limit, proportions kept", () => {
  assert.deepEqual(fitSize(4000, 3000), { width: 2000, height: 1500 });
  assert.deepEqual(fitSize(3000, 4000), { width: 1500, height: 2000 });
  assert.deepEqual(fitSize(800, 600), { width: 800, height: 600 });
  assert.deepEqual(fitSize(10000, 2), { width: 2000, height: 1 });
});

test("each reason an image is refused for has its own text", () => {
  const reasons = ["format", "type", "unreadable", "too_large", "empty", "ink", "kind", "not_svg", "svg_unreadable", "svg_too_deep"];
  const texts = reasons.map((reason) => errorText("cert_asset_invalid", { reason }));

  assert.equal(texts[0], "Формат не поддерживается, загрузите JPG или PNG.");
  for (const text of texts) assert.notEqual(text, errorText("cert_asset_invalid"));
});
