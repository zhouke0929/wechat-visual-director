import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

test("local installation or complete layouts cannot certify a WeChat sample", async (t) => {
  const vite = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: "custom",
  });
  t.after(() => vite.close());
  const { themeReview } = await vite.ssrLoadModule("/src/lib/theme-coverage.ts");
  const report = {
    local_delivery: "static_pass", rehearsal: { status: "pass" },
    coverage: { status: "complete", total_count: 21, covered_count: 21, missing_roles: [] },
  };
  const proof = { status: "owner_reported_pass", scope: "acceptance_fixture_saved_roundtrip", paths: ["clipboard", "api_draft"] };
  assert.equal(themeReview(report).status, "本机可用");
  assert.equal(themeReview(report).layout, "");
  assert.equal(themeReview(report, { ...proof, paths: ["clipboard"] }).verified, false);
  assert.equal(themeReview(report, { ...proof, scope: "unverified" }).verified, false);
  assert.equal(themeReview({ ...report, local_delivery: "blocking" }, proof).verified, false);
  assert.equal(themeReview(report, proof).status, "该版样稿已通过微信实测");
  const template = { ...report, design_review: { status: "review_required", unchanged_template_roles: Array(21).fill("same") } };
  assert.equal(themeReview(template).layout, "全部布局与示例相同");
  assert.equal(themeReview(template).status, "本机可用 · 建议看样张");
});
