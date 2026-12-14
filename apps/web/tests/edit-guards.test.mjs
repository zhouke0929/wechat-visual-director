import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

let vite;
before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: "custom",
  });
});
after(() => vite.close());

const metadata = { author: "林一", digest: "摘要", content_source_url: "", show_cover_pic: false };
const identity = { task_id: "draft", plan_id: "layout" };
const plan = { id: "layout", revision: 3 };
const guard = { ...identity, plan_revision: 3, content_revision: 2, body_hash: "body", cover_hash: "cover" };
const editor = { ...identity, revision: 2, delivery_guard: guard };

test("return and edit preserve a pending A → B → A, including a lost acknowledgement", async () => {
  const { metadataPending, sameDraft } = await vite.ssrLoadModule("/src/lib/edit-guards.ts");
  assert.ok(sameDraft(metadata, { ...metadata }));
  assert.equal(metadataPending(metadata, { ...metadata }, null), false);
  for (const change of [{ author: "" }, { digest: "" }, { content_source_url: "https://example.com" }, { show_cover_pic: true }]) {
    const sent = { ...metadata, ...change };
    assert.equal(metadataPending(metadata, sent, null), true);
    assert.equal(metadataPending(metadata, metadata, sent), true);
  }
  assert.equal(metadataPending(metadata, metadata, null, true), true);
});

test("body checks require matching task, plan and revisions but do not adopt a peer's cover", async () => {
  const { reviewedBodyGuard, belongsToPlan } = await vite.ssrLoadModule("/src/lib/edit-guards.ts");
  assert.equal(reviewedBodyGuard("draft", plan, editor), guard);
  assert.equal(reviewedBodyGuard("draft", plan, editor, { ...guard, cover_hash: "other" }), guard);
  assert.equal(reviewedBodyGuard("draft", plan, { ...editor, task_id: "other" }), null);
  assert.equal(reviewedBodyGuard("draft", plan, { ...editor, plan_id: "other" }), null);
  for (const change of [{ task_id: "different" }, { plan_id: "different" }, { content_revision: 3 }, { plan_revision: 4 }]) {
    const other = { ...guard, ...change };
    assert.equal(reviewedBodyGuard("draft", plan, { ...editor, delivery_guard: other }), null);
    assert.equal(reviewedBodyGuard("draft", plan, editor, other), null);
  }
  assert.equal(reviewedBodyGuard("draft", plan, editor, { ...guard, body_hash: "changed" }), null);
  assert.equal(belongsToPlan("draft", "layout", editor, { ...identity, task_id: "other" }), false);
  assert.equal(belongsToPlan("draft", "layout", editor, { ...identity, plan_id: "other" }), false);
});

// Exercise the actual read-only return flow, including responses assembled across writes.
test("return accepts only one consistent body and compares the same fields as autosave", async (t) => {
  const { readWorkbenchChanges } = await vite.ssrLoadModule("/src/lib/workbench-changes.ts");
  globalThis.window = { setTimeout, clearTimeout };
  t.after(() => { delete globalThis.window; });
  const task = { id: "draft", selected_plan_id: "layout", publication_draft_metadata: metadata };
  const detail = { task, review_path: "/tasks/draft", delivery_guard: guard };
  const images = { ...identity, items: [] };
  const cover = { ...identity, candidates: [] };
  const before = { detail, editor, images, cover, metadata };
  const responses = {
    draft: detail, "image-slots": images, "cover-candidates": cover,
    plans: { task_id: "draft", selected_plan_id: "layout", plans: [plan] },
    "content-editor": editor, "publication-readiness": {},
  };
  t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(init.method ?? "GET", "GET");
    return Response.json(responses[url.split("/").at(-1)]);
  });
  const old = { ...before, editor: { ...editor, delivery_guard: { ...guard, body_hash: "old" } } };
  assert.ok((await readWorkbenchChanges(old)).proof);
  responses["content-editor"] = { ...editor, revision: 1 };
  assert.equal(await readWorkbenchChanges(old), null, "the editor cannot lag its guard");
  responses["content-editor"] = editor;
  responses.plans.selected_plan_id = "other";
  assert.equal(await readWorkbenchChanges(old), null);
  responses.plans.selected_plan_id = "layout";
  responses["image-slots"] = { ...images, task_id: "other" };
  assert.equal(await readWorkbenchChanges(old), null);
  responses["image-slots"] = images;
  responses.draft = { ...detail, task: { ...task, publication_draft_metadata: { ...metadata, extra: "not an editable field" } } };
  assert.equal(await readWorkbenchChanges(before), null);
  responses.draft.task.publication_draft_metadata.author = "";
  assert.equal((await readWorkbenchChanges(before)).detail.task.publication_draft_metadata.author, "");
});
