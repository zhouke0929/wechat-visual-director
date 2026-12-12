import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

test("image reasons localize only the compiler prefix, including on repeated preview updates", async (t) => {
  const vite = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: "custom",
  });
  t.after(() => vite.close());
  const { imageReason } = await vite.ssrLoadModule("/src/lib/image-reason.ts");
  assert.equal(imageReason("recommended：窗边的木椅"), "建议配图：窗边的木椅");
  assert.equal(imageReason("optional："), "可选配图：");
  assert.equal(imageReason(imageReason("optional：recommended：原话")), "可选配图：recommended：原话");
  for (const text of ["", "作者写道 optional：说明", "旧配图说明", "recommended: 原话"]) {
    assert.equal(imageReason(text), text);
  }
});
