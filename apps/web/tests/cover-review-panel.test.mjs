import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

let vite, CoverReviewPanel;
const changedNotice = "正文有改动，可以看看封面是否还合适。";
const cardWarnings = /旧构思|依据原文已变|切换前的主题|正文有改动/;
before(async () => {
  vite = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    server: { middlewareMode: true, hmr: false },
    appType: "custom",
  });
  ({ CoverReviewPanel } = await vite.ssrLoadModule("/src/components/cover-review-panel.tsx"));
});
after(async () => { await vite?.close(); });

function panel(candidates, status, workspace = {}, busy = "") {
  return renderToStaticMarkup(createElement(CoverReviewPanel, {
    taskId: "fixture",
    busy,
    review: {
      real_generation_available: true,
      cover_brief: { reader_task: "测试阅读目标" },
      cover_source_status: status,
      reuse_sources: [],
      candidates: candidates.map((candidate, index) => ({
        id: String(index), candidate_index: index + 1, source_type: "ai_generated",
        content_url: "/fixture.png", selected: false, machine_checks: {}, ...candidate,
      })),
      ...workspace,
    },
  }));
}

function cards(html) {
  return html.match(/<article\b[^>]*>[\s\S]*?<\/article>/g) ?? [];
}

function button(html, label) {
  const matched = html.match(/<button\b[^>]*>[\s\S]*?<\/button>/g)?.find((b) => b.includes(label));
  assert.ok(matched, `missing button: ${label}`);
  return matched;
}

test("changed evidence gives one desk notice without blocking generation or candidate actions", () => {
  const crop = { scale: 2, offset_x: 0.1, offset_y: 0.05 };
  const html = panel([
    { cover_concept_status: "source_changed", selected: true, machine_checks: { crop_transform: crop } },
    { cover_concept_status: "source_changed" },
    { source_type: "controlled_source_image" },
  ], "source_changed");
  const items = cards(html);
  const [selected, alternative, reused] = items;
  assert.equal(items.length, 3);
  assert.equal(html.split(changedNotice).length - 1, 1);
  assert.ok(html.indexOf(changedNotice) < html.indexOf(selected));
  for (const card of items) assert.doesNotMatch(card, cardWarnings);
  assert.doesNotMatch(button(html, "用 API 生成"), / disabled|Agent/);
  assert.match(button(html, "用 API 生成"), /aria-description="根据当前标题和主题生成"/);
  assert.doesNotMatch(button(html, "主题封面"), / disabled/);
  assert.match(selected, /--cover-display-width:50%/);
  assert.doesNotMatch(button(selected, "调整封面显示区"), / disabled/);
  assert.match(button(selected, "已采用"), / disabled/);
  for (const card of [alternative, reused]) {
    assert.doesNotMatch(button(card, ">采用</button>"), / disabled/);
  }
});

test("previous concepts and different themes do not annotate cards or imply a body edit", () => {
  const html = panel([
    { cover_concept_status: "previous", cover_theme_mismatch: true },
    { cover_concept_status: "current", cover_theme_mismatch: true },
    { cover_concept_status: "previous" },
  ], "current");
  const items = cards(html);
  assert.equal(items.length, 3);
  assert.ok(!html.includes(changedNotice));
  for (const card of items) {
    assert.doesNotMatch(card, cardWarnings);
    assert.doesNotMatch(button(card, ">采用</button>"), / disabled/);
  }
  assert.doesNotMatch(button(html, "用 API 生成"), / disabled/);
  assert.match(button(html, "用 API 生成"), /aria-description="根据文章内容和当前主题生成"/);
});

test("changed source without an existing cover shows the fallback action without a warning", () => {
  const html = panel([], "source_changed");
  assert.ok(!html.includes(changedNotice));
  assert.doesNotMatch(button(html, "用 API 生成"), / disabled|Agent/);
  assert.match(button(html, "用 API 生成"), /aria-description="根据当前标题和主题生成"/);
  assert.doesNotMatch(button(html, "主题封面"), / disabled/);
});

test("a pending operation keeps generation disabled, even with a configured provider", () => {
  for (const status of ["current", "source_changed"]) {
    assert.match(button(panel([], status, {}, "generate"), "生成中…"), / disabled/);
    assert.match(button(panel([], status, {}, "upload"), "用 API 生成"), / disabled/);
  }
});

test("a selected cover outside the candidate sheet counts, even without a generation provider", () => {
  const html = panel([], "source_changed", {
    real_generation_available: false,
    selected_cover: { content_url: "/uploaded-cover.png", output_sha256: "fixture-cover" },
  });
  assert.equal(html.split(changedNotice).length - 1, 1);
  assert.match(html, /class="cover-current"/);
  assert.equal(html.match(/<img\b[^>]*src="[^"]*uploaded-cover.png"/g)?.length, 2);
  assert.doesNotMatch(html, /工作台生图未配置|cover-contact-sheet|人工兜底|受控资产|用 API 生成/);
  assert.doesNotMatch(button(html, "让 Agent 生成"), / disabled/);
  assert.match(html, /上传并采用/);
  assert.doesNotMatch(html, /需先更新封面构思/);
});

test("an empty cover desk offers actions, not a warning or a disabled generator", () => {
  const html = panel([], "source_changed", { real_generation_available: false });
  assert.doesNotMatch(html, /cover-current|cover-contact-sheet|工作台生图未配置|正文有改动|用 API 生成/);
  assert.doesNotMatch(button(html, "让 Agent 生成"), / disabled/);
  assert.ok(html.indexOf("让 Agent 生成") < html.indexOf("上传并采用"));
});

test("workspaces without receipts, including uploads and reused images, get no guessed warnings", () => {
  const html = panel([
    { source_type: "host_generated" }, { source_type: "custom_crop", selected: true },
    { source_type: "accepted_body_image" }, { cover_concept_status: "unknown" },
  ]);
  assert.doesNotMatch(html, cardWarnings);
  assert.doesNotMatch(button(html, "用 API 生成"), / disabled/);
});
