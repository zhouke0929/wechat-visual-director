import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

let vite, api;
before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: "custom",
  });
  api = await vite.ssrLoadModule("/src/lib/api.ts");
  globalThis.window = { setTimeout, clearTimeout };
});
after(async () => {
  delete globalThis.window;
  await vite.close();
});

const guard = {
  task_id: "draft", plan_id: "layout", plan_revision: 2, content_revision: 4,
  body_hash: "body", cover_hash: "cover",
};
const editor = { task_id: "draft", plan_id: "layout", revision: 4, delivery_guard: guard };

test("restore sends only confirmed IDs and the reviewed editor's version, without fetching a newer guard", async t => {
  const next = { ...editor, revision: 5, light_edits: [{ id: "one", status: "restored" }] };
  const request = t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(url, "/api/v1/article-tasks/draft/content-editor/restore");
    assert.equal(init.method, "POST");
    assert.deepEqual(JSON.parse(init.body), {
      ids: ["one"], confirm: true, expected_revision: 4, expected_delivery_guard: guard,
    });
    return Response.json(next);
  });
  assert.deepEqual(await api.restoreContentEdits(editor, ["one"]), next);
  assert.equal(request.mock.callCount(), 1);
});

test("stale or no longer restorable comparisons stay rejected without retrying", async t => {
  for (const status of [409, 422]) {
    const request = t.mock.method(globalThis, "fetch", async () =>
      Response.json({ error: { message: "本次不能恢复" } }, { status }));
    await assert.rejects(api.restoreContentEdits(editor, ["one", "three"]), {
      name: "Error", message: "本次不能恢复", constructor: api.ContentEditConflict,
    });
    assert.equal(request.mock.callCount(), 1);
    request.mock.restore();
  }
});
