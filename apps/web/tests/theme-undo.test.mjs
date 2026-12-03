import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

test("theme undo never falls back to restoring a whole plan", async (t) => {
  const vite = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: "custom",
  });
  t.after(() => vite.close());
  const { undoThemeSwitch } = await vite.ssrLoadModule("/src/lib/api.ts");
  const fetch = t.mock.method(globalThis, "fetch", async () =>
    Response.json({ error: { message: "接口不可用" } }, { status: 404 }),
  );
  await assert.rejects(undoThemeSwitch("test-task", "test-plan", 7), /接口不可用/);
  assert.equal(fetch.mock.callCount(), 1);
  const [url, init] = fetch.mock.calls[0].arguments;
  assert.equal(url, "/api/v1/article-tasks/test-task/plans/test-plan/theme/undo");
  assert.equal(init.method, "POST");
  assert.deepEqual(JSON.parse(init.body), { expected_plan_revision: 7 });
});
