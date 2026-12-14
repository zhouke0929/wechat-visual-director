import json
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from host_fixture import submit_fixture
from visual_director.component_catalog import VISUAL_SYSTEM_ORDER

from visual_director.main import (
    CreateMockDraftRequest,
    CreateWechatDraftRequest,
    _crop_cover,
    _fit_cover,
    create_app,
)
from visual_director.wechat_publisher import WechatPublishResult
from visual_director.image_provider import ManualImageProvider, MockImageProvider
from visual_director.publication import hash_json

from visual_director.visual_dna import IMAGE_STYLE_MANIFESTS


class _SuccessfulWechatPublisher:
    def __init__(self) -> None:
        self.publish_count = 0

    def status(self) -> dict:
        return {
            "schema_version": "publisher_status.v0.3",
            "provider": "wechat_api",
            "transport": "built_in",
            "credentials_configured": True,
            "credential_source": "local_env_file",
            "ready": True,
            "warnings": [],
        }

    def publish(self, revision, assets, read_asset) -> WechatPublishResult:
        self.publish_count += 1
        assert revision["id"]
        assert assets
        return WechatPublishResult(status="succeeded", media_id="REAL_MEDIA_001", error=None)


def test_draft_requests_accept_double_and_triple_digit_slots() -> None:
    for draft_slot in ("draft-2", "draft-9", "draft-10", "draft-19", "draft-100"):
        assert CreateMockDraftRequest(
            expected_task_version=1,
            draft_slot=draft_slot,
        ).draft_slot == draft_slot
        assert CreateWechatDraftRequest(
            expected_task_version=1,
            draft_slot=draft_slot,
        ).draft_slot == draft_slot


def test_cover_fit_preserves_both_edges_of_wide_source() -> None:
    source = Image.new("RGB", (1600, 900), "#55aa66")
    for x in range(100):
        for y in range(900):
            source.putpixel((x, y), (220, 40, 40))
            source.putpixel((1599 - x, y), (40, 70, 220))
    buffer = BytesIO()
    source.save(buffer, format="PNG")

    fitted = _fit_cover(buffer.getvalue())

    with Image.open(BytesIO(fitted)) as cover:
        assert cover.size == (1080, 864)
        assert cover.getpixel((0, 432))[0] > 180
        assert cover.getpixel((1079, 432))[2] > 180


def test_cover_display_area_focus_matches_editor_coordinates() -> None:
    source = Image.new("RGB", (1080, 864), "#ffffff")
    for x in range(540):
        for y in range(864):
            source.putpixel((x, y), (220, 40, 40))
            source.putpixel((1079 - x, y), (40, 70, 220))
    buffer = BytesIO()
    source.save(buffer, format="PNG")

    left_focus = _crop_cover(buffer.getvalue(), scale=2, offset_x=-0.5, offset_y=0)
    right_focus = _crop_cover(buffer.getvalue(), scale=2, offset_x=0.5, offset_y=0)

    with Image.open(BytesIO(left_focus)) as cover:
        assert cover.size == (900, 383)
        assert cover.getpixel((450, 191))[0] > 180
    with Image.open(BytesIO(right_focus)) as cover:
        assert cover.getpixel((450, 191))[2] > 180


class _FailThenSucceedWechatPublisher(_SuccessfulWechatPublisher):
    def publish(self, revision, assets, read_asset) -> WechatPublishResult:
        self.publish_count += 1
        if self.publish_count == 1:
            return WechatPublishResult(
                status="failed",
                media_id=None,
                error={
                    "code": "invalid_ip_whitelist",
                    "message": "当前出口 IP 未加入公众号白名单",
                    "retryable": True,
                },
            )
        return WechatPublishResult(status="succeeded", media_id="REAL_MEDIA_RETRY_001", error=None)


class _UnknownThenSucceedWechatPublisher(_SuccessfulWechatPublisher):
    def publish(self, revision, assets, read_asset) -> WechatPublishResult:
        self.publish_count += 1
        if self.publish_count == 1:
            return WechatPublishResult(
                status="unknown",
                media_id=None,
                error={
                    "code": "wechat_draft_result_unknown",
                    "message": "创建草稿时连接中断，结果未知。",
                    "retryable": False,
                },
            )
        return WechatPublishResult(status="succeeded", media_id="REAL_MEDIA_AFTER_RECONCILE", error=None)


def _png_bytes(width: int = 960, height: int = 540, color: tuple[int, int, int] = (30, 124, 112)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _prepare_publication_ready_task(client: TestClient) -> tuple[dict, dict]:
    markdown = """---
title: 三步完成志愿核对
article_type: tutorial_steps
---
# 三步完成志愿核对

先明确目标，再核对证据，最后形成行动清单。

## 行动路径

1. 明确目标院校
2. 核对官方位次
3. 形成志愿梯度

> 志愿表不是一次凭感觉排序，而是一组需要逐项验证的决策。
"""
    created = client.post(
        "/api/v1/article-tasks",
        files={"markdown_file": ("publication.md", markdown.encode("utf-8"), "text/markdown")},
    )
    assert created.status_code == 201
    task = created.json()["task"]
    cover = client.post(
        f'/api/v1/article-tasks/{task["id"]}/preflight/findings/missing_cover/replace-asset',
        data={"expected_task_version": task["version"]},
        files={"image_file": ("cover.png", _png_bytes(1080, 864), "image/png")},
    )
    assert cover.status_code == 200
    task = cover.json()["task"]
    generated = submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
    assert generated.status_code == 202
    task = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
    plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
    selected = client.post(
        f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/select',
        json={"plan_id": plan["id"], "expected_task_version": task["version"]},
    )
    assert selected.status_code == 200
    task = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
    slots = client.get(
        f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/image-slots'
    ).json()["items"]
    for item in slots:
        skipped = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/image-slots/{item["image_slot_id"]}/skip',
            json={"expected_image_revision": item["state"]["image_revision"]},
        )
        assert skipped.status_code == 200
    task = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
    return task, plan


def _freeze_publication(client: TestClient, task: dict, key: str = "freeze-publication") -> dict:
    response = client.post(
        f'/api/v1/article-tasks/{task["id"]}/publication-revisions',
        headers={"Idempotency-Key": key, "X-Operator-Id": "operator"},
        json={
            "expected_task_version": task["version"],
            "metadata": {
                "author": "示例号",
                "digest": "一份可以逐项执行的志愿核对清单。",
                "content_source_url": "",
                "show_cover_pic": True,
            },
        },
    )
    assert response.status_code == 201
    return response.json()


def test_content_editor_autosaves_blocks_refreshes_preview_and_freezes_clean_html(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "content-editor.db"))
    with TestClient(app) as client:
        task, plan = _prepare_publication_ready_task(client)
        editor = client.get(f'/api/v1/article-tasks/{task["id"]}/content-editor')
        assert editor.status_code == 200
        editor_document = editor.json()
        paragraph = next(item for item in editor_document["blocks"] if item["type"] == "paragraph")

        preview = client.get(editor_document["preview_url"])
        assert preview.status_code == 200
        assert 'data-editor-title="true"' in preview.text
        assert f'data-editor-block-ids="{paragraph["block_id"]}"' in preview.text

        edited_copy = "正文示例：按钮的 onclick = 默认值；only = enabled；这里的 asset:// 是示例文字。"
        saved = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/content-editor',
            headers={"X-Operator-Id": "operator"},
            json={
                "expected_revision": editor_document["revision"],
                "target": "block",
                "block_id": paragraph["block_id"],
                "content": edited_copy,
            },
        )
        assert saved.status_code == 200
        saved_document = saved.json()
        assert saved_document["revision"] == editor_document["revision"] + 1
        assert next(
            item for item in saved_document["blocks"] if item["block_id"] == paragraph["block_id"]
        )["content"] == edited_copy
        assert edited_copy in client.get(saved_document["preview_url"]).text

        ordered = next(item for item in saved_document["blocks"] if item["type"] == "ordered_list")
        edited_steps = ["明确新的目标院校", *ordered["content"][1:]]
        saved_image_fact = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/content-editor',
            headers={"X-Operator-Id": "operator"},
            json={
                "expected_revision": saved_document["revision"],
                "target": "block",
                "block_id": ordered["block_id"],
                "content": edited_steps,
            },
        )
        assert saved_image_fact.status_code == 200
        saved_document = saved_image_fact.json()
        refreshed_plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        structured_slots = [
            slot for slot in refreshed_plan["image_slots"]
            if slot["purpose"] == "structured_infographic" and ordered["block_id"] in slot["source_block_ids"]
        ]
        assert structured_slots
        assert edited_steps[0] in structured_slots[0]["visual_intent"]["fact_anchors"]
        assert edited_steps[0] in client.get(saved_document["preview_url"]).text

        stale = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/content-editor',
            json={
                "expected_revision": editor_document["revision"],
                "target": "title",
                "content": "过期窗口不应覆盖新内容",
            },
        )
        assert stale.status_code == 409

        frozen = _freeze_publication(client, task, key="freeze-edited-content")
        frozen_html = client.get(
            f'/api/v1/publication-revisions/{frozen["revision"]["id"]}/content'
        ).text
        assert edited_copy in frozen_html
        assert "data-editor-title" not in frozen_html
        assert "data-editor-block-ids" not in frozen_html
        assert frozen["revision"]["plan_id"] == plan["id"]


def test_legacy_optional_empty_field_is_cleaned_at_freeze_without_changing_preview(tmp_path: Path) -> None:
    with TestClient(create_app(str(tmp_path / "legacy-empty-field.db"))) as client:
        task, plan = _prepare_publication_ready_task(client)
        repo = client.app.state.repository
        artifact_id = plan["preview_artifact_id"]
        old = repo.get_artifact_record(artifact_id)["html"]
        empty = '<p data-theme-field="caption" style="max-width:100%;border:0;"></p>'
        ornament = '<span style="width:16px;height:3px;background-color:#aaa;"></span>'
        legacy = old.replace("</main>", empty + ornament + "</main>")
        repo.connection.execute("UPDATE artifacts SET html = ? WHERE id = ?", (legacy, artifact_id))
        repo.connection.commit()
        assert client.get(f'/api/v1/article-tasks/{task["id"]}/publication-readiness').json()["ready"]
        revision = _freeze_publication(client, task)["revision"]
        frozen = repo.get_publication_revision(revision["id"])["frozen_html"]
        assert empty not in frozen
        assert 'width:16px;height:3px;background-color:#aaa;">&#160;</span>' in frozen
        assert repo.get_artifact_record(artifact_id)["html"] == legacy


def test_official_themes_deliver_actual_images_without_blocking_prose(tmp_path: Path) -> None:
    markdown = (
        "# 周末观察笔记\n\n说明文字：only = enabled，asset:// 只是协议名。\n\n"
        "## 三个观察步骤\n\n1. 找到一个具体画面\n2. 写下看到的细节\n3. 记录真实发生的事\n\n"
        "## 原稿照片\n\n![](./without-caption.png)\n\n![街边窗户的反光](./with-caption.png)\n\n"
        "> 停留片刻再下判断。\n\n| 项目 | 记录方式 |\n| --- | --- |\n| 光线 | 文字记录 |\n"
    )
    with TestClient(create_app(str(tmp_path / "html-delivery-matrix.db"), image_provider=ManualImageProvider())) as client:
        created = client.post("/api/v1/article-tasks", data={"article_type": "tutorial_steps"},
                              files={"markdown_file": ("matrix.md", markdown.encode(), "text/markdown")})
        assert created.status_code == 201, created.text
        payload = created.json()
        task = payload["task"]
        task_url = f'/api/v1/article-tasks/{task["id"]}'
        image = {"image_file": ("sample.png", _png_bytes(), "image/png")}
        for item in payload["input_summary"]["preflight_report"]["findings"]:
            assert item["code"] in {"missing_cover", "source_image_requires_import"}
            data = {"expected_task_version": task["version"]}
            if item["block_id"]:
                data["block_id"] = item["block_id"]
            response = client.post(f'{task_url}/preflight/findings/{item["code"]}/replace-asset', data=data, files=image)
            assert response.status_code == 200, response.text
            task = response.json()["task"]
        generated = submit_fixture(client, f"{task_url}", task["version"])
        assert generated.status_code == 202, generated.text
        plan = client.get(f"{task_url}/plans").json()["plans"][0]
        plan_url = f'{task_url}/plans/{plan["id"]}'
        slots = client.get(f"{plan_url}/image-slots").json()["items"]
        assert slots
        for index, slot in enumerate(slots):
            slot_url = f'{plan_url}/image-slots/{slot["image_slot_id"]}'
            data = {"expected_image_revision": slot["state"]["image_revision"]}
            response = client.post(f"{slot_url}/skip", json=data) if index else client.post(f"{slot_url}/replace", data=data, files=image)
            assert response.status_code == 200, response.text

        for theme in VISUAL_SYSTEM_ORDER:
            if theme != plan["visual_system"]:
                response = client.patch(f"{plan_url}/theme", json={"visual_system": theme, "expected_plan_revision": plan["revision"]})
                assert response.status_code == 200, (theme, response.text)
                plan = response.json()["plan"]
            readiness = client.get(f"{task_url}/publication-readiness").json()
            assert readiness["ready"], (theme, readiness["blockers"])
            copied = client.get(f"{task_url}/clipboard", headers={"X-Local-Intent": "local-operator"},
                                params={"plan_id": plan["id"], "plan_revision": plan["revision"], "content_revision": 0})
            assert copied.status_code == 200, (theme, copied.text[:800])
            assert copied.json()["image_count"] >= 3, theme
            assert "asset:// 只是协议名" in copied.json()["html"], theme


@pytest.mark.parametrize("operation", ["undo", "restore"])
def test_restoring_theme_rebinds_infographic_to_current_article(tmp_path: Path, operation: str) -> None:
    app = create_app(str(tmp_path / "edited-theme-history.db"))
    with TestClient(app) as client:
        task, plan = _prepare_publication_ready_task(client)
        task_url = f'/api/v1/article-tasks/{task["id"]}'
        plan_url = f'{task_url}/plans/{plan["id"]}'
        new_theme = next(theme for theme in VISUAL_SYSTEM_ORDER if theme != plan["visual_system"])
        switched = client.patch(f"{plan_url}/theme", json={
            "visual_system": new_theme, "expected_plan_revision": plan["revision"],
        })
        assert switched.status_code == 200, switched.text
        editor = client.get(f"{task_url}/content-editor").json()
        ordered = next(item for item in editor["blocks"] if item["type"] == "ordered_list")
        updated = "重新核对最新的目标院校"
        saved = client.patch(f"{task_url}/content-editor", json={
            "expected_revision": editor["revision"], "target": "block",
            "block_id": ordered["block_id"], "content": [updated, *ordered["content"][1:]],
        })
        assert saved.status_code == 200, saved.text
        suffix = "undo" if operation == "undo" else f'revisions/{plan["revision"]}/restore'
        result = client.post(f"{plan_url}/{suffix}", json={"expected_plan_revision": switched.json()["revision"]})
        assert result.status_code == 200, result.text
        restored = client.get(f"{task_url}/plans").json()["plans"][0]
        assert restored["visual_system"] == plan["visual_system"]
        assert updated in client.get(result.json()["preview_url"]).text
        assert any(updated in slot["visual_intent"]["fact_anchors"] for slot in restored["image_slots"])


@pytest.mark.parametrize("switch_after_edit", [False, True])
def test_host_image_context_after_content_edit_accepts_fresh_bound_facts(tmp_path: Path, switch_after_edit: bool) -> None:
    app = create_app(str(tmp_path / "edited-host-image.db"), image_provider=ManualImageProvider())
    with TestClient(app) as client:
        task, plan = _prepare_publication_ready_task(client)
        task_url = f'/api/v1/article-tasks/{task["id"]}'
        plan_url = f'{task_url}/plans/{plan["id"]}'
        editor = client.get(f"{task_url}/content-editor").json()
        ordered = next(item for item in editor["blocks"] if item["type"] == "ordered_list")
        slot_id = next(slot["image_slot_id"] for slot in plan["image_slots"]
                       if slot["purpose"] == "structured_infographic" and ordered["block_id"] in slot["source_block_ids"])

        def request_for_slot():
            requests = client.get(f"{plan_url}/host-image-context").json()["requests"]
            return next(request for request in requests if request["image_slot_id"] == slot_id)

        def import_candidate(request):
            return client.post(
                f"{plan_url}/image-slots/{slot_id}/host-import",
                data={key: str(request[key]) for key in ("request_id", "expected_plan_revision", "expected_image_revision")},
                files={"image_file": ("host.png", _png_bytes(), "image/png")},
            )

        before = request_for_slot()
        updated = "先复核目标院校"
        saved = client.patch(f"{task_url}/content-editor", json={
            "expected_revision": editor["revision"], "target": "block",
            "block_id": ordered["block_id"], "content": [updated, *ordered["content"][1:]],
        })
        assert saved.status_code == 200, saved.text
        after = request_for_slot()
        assert updated in after["locked_copy"]
        assert after["request_id"] != before["request_id"]
        if switch_after_edit:
            theme = next(theme for theme in VISUAL_SYSTEM_ORDER if theme != plan["visual_system"])
            switched = client.patch(f"{plan_url}/theme", json={
                "visual_system": theme, "expected_plan_revision": plan["revision"],
            })
            assert switched.status_code == 200, switched.text
        assert import_candidate(before).status_code == 409
        imported = import_candidate(after)
        assert imported.status_code == 200, imported.text


def test_edited_infographic_facts_block_delivery_but_unrelated_text_does_not(tmp_path: Path) -> None:
    with TestClient(create_app(str(tmp_path / "infographic-delivery.db"), image_provider=ManualImageProvider())) as client:
        task, plan = _prepare_publication_ready_task(client)
        task_url = f'/api/v1/article-tasks/{task["id"]}'
        plan_url = f'{task_url}/plans/{plan["id"]}'
        requests = client.get(f"{plan_url}/host-image-context").json()["requests"]
        request = next(item for item in requests if item["locked_copy"])
        slot_url = f'{plan_url}/image-slots/{request["image_slot_id"]}'
        imported = client.post(f"{slot_url}/host-import",
                               data={key: str(request[key]) for key in ("request_id", "expected_plan_revision", "expected_image_revision")},
                               files={"image_file": ("host.png", _png_bytes(), "image/png")})
        assert imported.status_code == 200, imported.text
        state = imported.json()["image_slot"]
        selected = state["candidates"][0]["id"]
        adopted = client.post(f"{slot_url}/candidates/{selected}/accept",
                              json={"expected_image_revision": state["image_revision"], "text_verified": True})
        assert adopted.status_code == 200, adopted.text

        def edit_block(block_type, transform):
            editor = client.get(f"{task_url}/content-editor").json()
            block = next(item for item in editor["blocks"] if item["type"] == block_type)
            response = client.patch(f"{task_url}/content-editor", json={
                "expected_revision": editor["revision"], "target": "block", "block_id": block["block_id"],
                "content": transform(block["content"]),
            })
            assert response.status_code == 200, response.text

        edit_block("paragraph", lambda old: old + "补了一句过渡。")
        assert client.get(f"{task_url}/publication-readiness").json()["ready"]
        edit_block("ordered_list", lambda items: ["重新设置目标条件", *items[1:]])
        readiness = client.get(f"{task_url}/publication-readiness").json()
        assert not readiness["ready"]
        assert "image_slot_content_changed" in {item["code"] for item in readiness["blockers"]}
        slots = client.get(f"{plan_url}/image-slots").json()["items"]
        state = next(item["state"] for item in slots if item["image_slot_id"] == request["image_slot_id"])
        assert state["selected_candidate_id"] == selected
        skipped = client.post(f"{slot_url}/skip", json={"expected_image_revision": state["image_revision"]})
        assert skipped.status_code == 200
        assert client.get(f"{task_url}/publication-readiness").json()["ready"]


def test_legacy_missing_preflight_rebuild_keeps_adopted_cover(tmp_path: Path) -> None:
    with TestClient(create_app(str(tmp_path / "missing-preflight.db"))) as client:
        task, plan = _prepare_publication_ready_task(client)
        repo = client.app.state.repository
        t = repo.get_task(task["id"])
        summary = t["input_summary"]
        summary.pop("preflight_report")
        repo.connection.execute("UPDATE tasks SET input_summary_json = ? WHERE id = ?", (json.dumps(summary), task["id"]))
        repo.connection.commit()
        task_url = f'/api/v1/article-tasks/{task["id"]}'
        assert client.get(f"{task_url}/publication-readiness").json()["ready"]
        report = client.get(task_url).json()["input_summary"]["preflight_report"]
        cover = next(item for item in report["findings"] if item["code"] == "missing_cover")
        assert cover["resolution_evidence"]["asset_id"] == repo.list_preflight_asset_replacements(task["id"])[0]["id"]
        fallback = client.post(f'{task_url}/plans/{plan["id"]}/cover-candidates/fallback', json={"expected_task_version": t["version"]})
        assert fallback.status_code == 200, fallback.text


def test_imported_candidate_does_not_reopen_skipped_slot_in_delivery(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "skipped-image-delivery.db"), image_provider=ManualImageProvider())
    with TestClient(app) as client:
        task, plan = _prepare_publication_ready_task(client)
        task_url = f'/api/v1/article-tasks/{task["id"]}'
        url = f'{task_url}/plans/{plan["id"]}'
        request = client.get(f"{url}/host-image-context").json()["requests"][0]
        imported = client.post(
            f'{url}/image-slots/{request["image_slot_id"]}/host-import',
            data={key: str(request[key]) for key in ("request_id", "expected_plan_revision", "expected_image_revision")},
            files={"image_file": ("host.png", _png_bytes(), "image/png")},
        )
        assert imported.status_code == 200, imported.text
        state = imported.json()["image_slot"]
        assert state["decision"] == "skipped"
        assert state["candidates"][0]["provider"] == "host_agent"
        readiness = client.get(f"{task_url}/publication-readiness").json()
        assert readiness["ready"], readiness["blockers"]
        frozen = _freeze_publication(client, task)
        assert frozen["revision"]["compatibility_report"]["status"] == "pass"


def test_missing_frozen_asset_finishes_create_and_retry_without_leaving_a_lock(tmp_path: Path) -> None:
    class Publisher(_SuccessfulWechatPublisher):
        def publish(self, revision, assets, read_asset):
            read_asset(assets[0]["id"])
            pytest.fail("Missing asset must prevent draft creation")
    app = create_app(str(tmp_path / "missing-frozen-asset.db"), wechat_publisher=Publisher())
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task)
        revision = frozen["revision"]
        asset = app.state.repository.list_publication_assets(revision["id"])[0]
        app.state.repository.get_publication_asset(asset["id"])[0].unlink()
        result = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/wechat-draft',
            headers={"Idempotency-Key": "missing-asset-create"},
            json={"expected_task_version": frozen["task"]["version"], "draft_slot": revision["suggested_draft_slot"]},
        )
        assert result.status_code == 200, result.text
        first = result.json()
        assert first["operation"]["status"] == "failed"
        assert first["operation"]["last_error"]["code"] == "delivery_bundle_invalid"
        repeated = client.post(
            f'/api/v1/draft-operations/{first["operation"]["id"]}/wechat-retry',
            headers={"Idempotency-Key": "missing-asset-retry"},
            json={"expected_task_version": first["task"]["version"], "expected_operation_version": first["operation"]["version"]},
        )
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["operation"]["status"] == "failed"
        assert app.state.repository.has_blocking_draft_operation(task["id"]) is None


def test_publication_readiness_reports_missing_cover_once_with_specific_action(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "publication-missing-cover.db"))
    with TestClient(app) as client:
        markdown = """# 社区书店关系经营

## 从折扣转向长期关系

价格只能促成一次交易，稳定体验才可能形成长期连接。
"""
        created = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("bookstore.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()
        task = created["task"]
        generated = submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        assert generated.status_code == 202
        task = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        selected = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/select',
            json={"plan_id": plan["id"], "expected_task_version": task["version"]},
        )
        assert selected.status_code == 200

        readiness = client.get(f'/api/v1/article-tasks/{task["id"]}/publication-readiness')
        assert readiness.status_code == 200
        blockers = readiness.json()["blockers"]
        assert [item["code"] for item in blockers].count("cover_asset_not_controlled") == 1
        assert "preflight_not_ready" not in {item["code"] for item in blockers}
        assert [item["message"] for item in blockers].count("封面尚未进入受控资产库") == 1
        assert "仍有未处理的预检发布阻断项" not in {item["message"] for item in blockers}


def test_batch_delete_tasks_removes_local_records_and_assets_but_keeps_other_tasks(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "batch-delete.db"))
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        revision = _freeze_publication(client, task, key="freeze-for-delete")["revision"]
        retained = client.post(
            "/api/v1/article-tasks",
            files={
                "markdown_file": (
                    "retained.md",
                    b"---\ntitle: Retained task\n---\n# Retained task\n\nKeep this task.",
                    "text/markdown",
                )
            },
        ).json()["task"]

        repository = app.state.repository
        replacement = repository.connection.execute(
            "SELECT output_filename FROM preflight_asset_replacements WHERE task_id = ?",
            (task["id"],),
        ).fetchone()
        assert replacement is not None
        image_path = repository.image_asset_dir / replacement["output_filename"]
        publication_dir = repository.publication_asset_dir / revision["id"]
        assert image_path.exists()
        assert publication_dir.exists()

        response = client.post(
            "/api/v1/article-tasks/batch-delete",
            json={"task_ids": [task["id"], "missing-task", task["id"]]},
        )

        assert response.status_code == 200
        result = response.json()
        assert result["schema_version"] == "task_batch_delete_result.v0.1"
        assert result["deleted_count"] == 1
        assert result["deleted_task_ids"] == [task["id"]]
        assert result["missing_task_ids"] == ["missing-task"]
        assert result["asset_cleanup_warnings"] == []
        assert client.get(f'/api/v1/article-tasks/{task["id"]}').status_code == 404
        assert client.get(f'/api/v1/article-tasks/{retained["id"]}').status_code == 200
        assert not image_path.exists()
        assert not publication_dir.exists()
        assert repository.connection.execute(
            "SELECT COUNT(*) FROM tasks WHERE id = ?",
            (task["id"],),
        ).fetchone()[0] == 0
        for table in (
            "artifacts",
            "plans",
            "plan_revisions",
            "audit_events",
            "image_slot_states",
            "image_candidates",
            "cover_candidates",
            "preflight_asset_replacements",
            "publication_revisions",
            "draft_slots",
            "draft_operations",
        ):
            count = repository.connection.execute(
                f"SELECT COUNT(*) FROM {table} WHERE task_id = ?",
                (task["id"],),
            ).fetchone()[0]
            assert count == 0, table
        assert repository.connection.execute(
            "SELECT COUNT(*) FROM recent_article_component_summaries WHERE task_id = ?",
            (task["id"],),
        ).fetchone()[0] == 1


def test_task_list_supports_server_side_pagination_without_breaking_legacy_clients(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "task-pages.db"))
    with TestClient(app) as client:
        for index in range(11):
            response = client.post(
                "/api/v1/article-tasks",
                files={
                    "markdown_file": (
                        f"task-{index}.md",
                        f"---\ntitle: 历史任务 {index:02d}\n---\n# 历史任务 {index:02d}\n\n正文。".encode("utf-8"),
                        "text/markdown",
                    )
                },
            )
            assert response.status_code == 201

            task = response.json()["task"]
            planned = submit_fixture(client, f"/api/v1/article-tasks/{task['id']}", task["version"])
            assert planned.status_code == 202, planned.text

        page = client.get("/api/v1/article-tasks", params={"page": 2, "page_size": 4})
        assert page.status_code == 200
        payload = page.json()
        assert payload["schema_version"] == "article_task_page.v0.1"
        assert len(payload["items"]) == 4
        assert payload["page"] == 2
        assert payload["page_size"] == 4
        assert payload["total"] == 11
        assert payload["total_pages"] == 3
        assert payload["has_previous"] is True
        assert payload["has_next"] is True

        last_page = client.get("/api/v1/article-tasks", params={"page": 3, "page_size": 4}).json()
        assert len(last_page["items"]) == 3
        assert last_page["has_next"] is False

        legacy = client.get("/api/v1/article-tasks").json()
        assert len(legacy["items"]) == 11
        assert legacy["next_cursor"] is None

        # Search covers the full history, not just the visible page.
        matches = client.get("/api/v1/article-tasks", params={"q": "任务 0", "page": 2, "page_size": 4}).json()
        assert matches["total"] == 10
        assert matches["total_pages"] == 3
        assert len(matches["items"]) == 4
        assert all("任务 0" in item["title"] for item in matches["items"])
        single = client.get("/api/v1/article-tasks", params={"q": "历史任务 10"}).json()
        assert single["total"] == 1
        assert single["items"][0]["title"] == "历史任务 10"
        for literal in ("%", "_", "'", "不存在的文章"):
            empty = client.get("/api/v1/article-tasks", params={"q": literal}).json()
            assert empty["total"] == 0
            assert empty["items"] == []
        assert client.get("/api/v1/article-tasks", params={"q": " "}).json() == legacy
        assert client.get("/api/v1/article-tasks", params={"page": 0, "page_size": 4}).status_code == 422
        assert client.get("/api/v1/article-tasks", params={"page": 1, "page_size": 51}).status_code == 422


def test_batch_delete_tasks_requires_at_least_one_id(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "batch-delete-validation.db"))
    with TestClient(app) as client:
        response = client.post("/api/v1/article-tasks/batch-delete", json={"task_ids": []})

    assert response.status_code == 422


def test_batch_delete_tasks_blocks_unknown_draft_operations(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VISUAL_DIRECTOR_ENABLE_MOCK_FAILURES", "1")
    app = create_app(str(tmp_path / "batch-delete-active-draft.db"))
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task, key="freeze-before-guarded-delete")
        unknown = client.post(
            f'/api/v1/publication-revisions/{frozen["revision"]["id"]}/draft-operations',
            headers={"Idempotency-Key": "unknown-before-delete"},
            json={
                "expected_task_version": frozen["task"]["version"],
                "draft_slot": "primary",
                "simulation_mode": "unknown",
            },
        ).json()

        blocked = client.post(
            "/api/v1/article-tasks/batch-delete",
            json={"task_ids": [task["id"]]},
        )
        assert blocked.status_code == 409
        assert "结果未知" in blocked.json()["error"]["message"]

        resolved = client.post(
            f'/api/v1/draft-operations/{unknown["operation"]["id"]}/resolve-unknown',
            headers={"Idempotency-Key": "resolve-before-delete", "X-Operator-Id": "product_owner"},
            json={
                "expected_task_version": unknown["task"]["version"],
                "expected_operation_version": unknown["operation"]["version"],
                "outcome": "confirmed_not_created",
                "evidence": "已核对公众号后台，确认没有产生草稿。",
            },
        )
        assert resolved.status_code == 200
        deleted = client.post(
            "/api/v1/article-tasks/batch-delete",
            json={"task_ids": [task["id"]]},
        )
        assert deleted.status_code == 200
        assert deleted.json()["deleted_count"] == 1


def test_create_task_idempotency_replays_and_rejects_conflicting_source(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "idempotency.db"))
    markdown = """---
title: 三步核对志愿
article_type: tutorial_steps
---
# 三步核对志愿

## 第一步

核对官方数据。
"""
    headers = {"Idempotency-Key": "create-task-stable-key"}
    with TestClient(app) as client:
        first = client.post(
            "/api/v1/article-tasks",
            headers=headers,
            files={"markdown_file": ("article.md", markdown.encode("utf-8"), "text/markdown")},
        )
        replay = client.post(
            "/api/v1/article-tasks",
            headers=headers,
            files={"markdown_file": ("article.md", markdown.encode("utf-8"), "text/markdown")},
        )
        conflict = client.post(
            "/api/v1/article-tasks",
            headers=headers,
            files={
                "markdown_file": (
                    "changed.md",
                    markdown.replace("核对官方数据", "复核录取规则").encode("utf-8"),
                    "text/markdown",
                )
            },
        )

    assert first.status_code == 201
    assert first.json()["idempotency_replayed"] is False
    assert replay.status_code == 201
    assert replay.json()["idempotency_replayed"] is True
    assert replay.json()["task"]["id"] == first.json()["task"]["id"]
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "version_conflict"


def test_create_generate_preview_and_change_selection(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "test.db"))
    with TestClient(app) as client:
        markdown = """---
title: 五步核对
article_type: tutorial_steps
---
# 五步核对

先核对事实。

## 第一步

1. 保存成绩
2. 查看位次
"""
        created = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("sample.md", markdown.encode("utf-8"), "text/markdown")},
            data={"account_id": "default"},
        )
        assert created.status_code == 201
        task = created.json()["task"]

        generated = submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        assert generated.status_code == 202

        detail = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
        assert detail["status"] == "plan_selected"
        plans = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"]
        assert len(plans) == 1
        assert detail["selected_plan_id"] == plans[0]["id"]
        preview = client.get(plans[0]["preview_url"])
        assert preview.status_code == 200
        assert "width:100%" in preview.text
        assert "width:390px" not in preview.text

        history = app.state.repository.list_recent_component_summaries("default", 5)
        assert history == []


def test_create_task_returns_preflight_report_and_preserves_original(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "preflight.db"))
    with TestClient(app) as client:
        markdown = "\ufeff---\r\ntitle: 结构预检\r\n---\r\n# 结构预检\r\n\r\n## 第一节\r\n\r\n正文。\r\n"
        response = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("preflight.md", markdown.encode("utf-8"), "text/markdown")},
        )

        assert response.status_code == 201
        payload = response.json()
        assert payload["review_path"] is None  # Source is preserved before a reviewable plan exists.
        report = payload["input_summary"]["preflight_report"]
        assert report["status"] == "REVIEW"
        assert {item["code"] for item in report["findings"]} == {"missing_cover"}
        task = app.state.repository.get_task(payload["task"]["id"])
        assert task["markdown"] == markdown
        assert task["normalized_markdown"].startswith("---\n")
        assert task["source_hash"] != task["normalized_hash"]


def test_publication_draft_metadata_autosaves_without_changing_task_version(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "publication-draft-autosave.db"))
    with TestClient(app) as client:
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("draft.md", "# 自动保存\n\n正文。".encode("utf-8"), "text/markdown")},
        ).json()["task"]
        saved = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/publication-draft',
            headers={"X-Operator-Id": "operator"},
            json={
                "author": "示例号",
                "digest": "刷新页面后仍然保留",
                "content_source_url": "https://example.com/source",
                "show_cover_pic": False,
            },
        )
        assert saved.status_code == 200
        assert saved.json()["metadata"]["digest"] == "刷新页面后仍然保留"
        detail = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
        assert detail["version"] == task["version"]
        assert detail["publication_draft_metadata"] == saved.json()["metadata"]
        events = app.state.repository.list_audit_events(task["id"])
        assert events[-1]["event_type"] == "publication_draft_autosaved"


def test_publication_metadata_rejects_stale_editor_without_overwriting_or_echo(tmp_path: Path) -> None:
    with TestClient(create_app(str(tmp_path / "metadata-conflict.db"))) as client:
        task = client.post("/api/v1/article-tasks", files={
            "markdown_file": ("note.md", "# 记录\n\n正文。".encode(), "text/markdown")
        }).json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        original = task["publication_draft_metadata"]
        first = dict(original, author="林一")
        second = dict(original, digest="尚未确认的摘要")
        endpoint = url + "/publication-draft"
        for _ in range(2):
            response = client.patch(endpoint, json=dict(first, expected_metadata=original))
            assert response.status_code == 200 and response.json()["metadata"] == first
        conflict = client.patch(endpoint, json=dict(second, expected_metadata=original))
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "metadata_conflict"
        assert "林一" not in conflict.text and "尚未确认" not in conflict.text
        assert client.get(url).json()["task"]["publication_draft_metadata"] == first
        revised = dict(first, digest=second["digest"])
        assert client.patch(endpoint, json=dict(revised, expected_metadata=first)).json()["metadata"] == revised


def test_create_task_rejects_hard_block_and_planner_rejects_heading_jump(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "preflight-gates.db"))
    with TestClient(app) as client:
        blocked = client.post(
            "/api/v1/article-tasks",
            files={
                "markdown_file": (
                    "secret.md",
                    b"# title\n\nAPI_KEY=" + b"sk-" + b"sensitive-secret-value",
                    "text/markdown",
                )
            },
        )
        assert blocked.status_code == 422
        assert blocked.json()["error"]["code"] == "preflight_blocked"

        conflicted_markdown = """---
title: 标题 A
cover: ./cover.jpg
---
# 标题 A

## 正文

#### 跳级小节

内容。
"""
        created = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("conflict.md", conflicted_markdown.encode("utf-8"), "text/markdown")},
        )
        assert created.status_code == 201
        task = created.json()["task"]
        generated = submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        assert generated.status_code == 409
        assert generated.json()["error"]["code"] == "preflight_confirmation_required"


def test_source_priority_and_unsectioned_prose_need_no_ack_before_delivery(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "preflight-ack.db"))
    with TestClient(app) as client:
        markdown = """---
title: 后台长标题
cover: ./cover.jpg
article_type: data_policy
---
# 正文视觉标题

只有一段正文，没有章节标题。
"""
        created = client.post(
            "/api/v1/article-tasks",
            data={"article_type": "lively_growth", "title_override": "交付标题"},
            files={"markdown_file": ("ack.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()
        task = created["task"]
        report = created["input_summary"]["preflight_report"]
        assert report["planning_allowed"] is True
        assert report["draft_creation_allowed"] is False

        assert task["title"] == "交付标题" and task["article_type"] == "lively_growth"
        assert report["source_decisions"]["title_source_conflict"]["selected_source"] == "override"
        assert report["source_decisions"]["article_type_conflict"] == {"requested": "lively_growth", "frontmatter": "data_policy"}
        assert [f["code"] for f in report["findings"]] == ["cover_requires_import"]
        assert [w["code"] for w in created["input_summary"]["warnings"]] == ["cover_requires_import"]
        assert report["quality_dimensions"]["semantic_risk"] == "pass"
        stale_client = client.post(
            f'/api/v1/article-tasks/{task["id"]}/preflight/findings/no_sections/acknowledge',
            json={"expected_task_version": task["version"], "block_id": None},
        )
        assert stale_client.status_code == 404
        cover = client.post(
            f'/api/v1/article-tasks/{task["id"]}/preflight/findings/cover_requires_import/replace-asset',
            headers={"X-Operator-Id": "operator"},
            data={"expected_task_version": task["version"]},
            files={"image_file": ("cover.png", _png_bytes(1080, 864), "image/png")},
        )
        assert cover.status_code == 200
        final_report = cover.json()["input_summary"]["preflight_report"]
        assert final_report["draft_creation_allowed"] is True
        assert all(item.get("resolved_by") == "operator" for item in final_report["findings"])
        events = app.state.repository.list_audit_events(task["id"])
        assert "preflight_acknowledged" not in [item["event_type"] for item in events]


def test_draft_blocking_asset_cannot_be_acknowledged(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "preflight-asset.db"))
    with TestClient(app) as client:
        markdown = """# 资产检查

## 正文

内容。
"""
        created = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("asset.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()
        response = client.post(
            f'/api/v1/article-tasks/{created["task"]["id"]}/preflight/findings/missing_cover/acknowledge',
            json={"expected_task_version": created["task"]["version"], "block_id": None},
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "finding_not_acknowledgeable"


def test_editable_legacy_plan_accepts_two_original_images_without_ack_or_losing_review_path(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "legacy-originals.db"))
    with TestClient(app) as client:
        markdown = "# 旧巷散记\n\n顺着长街走。\n\n![城门](gate.png)\n\n![小铺](shop.png)"
        task = client.post("/api/v1/article-tasks",
                           files={"markdown_file": ("散记.md", markdown.encode(), "text/markdown")}).json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        assert submit_fixture(client, url, task["version"]).status_code == 202
        detail = client.get(url).json()
        initial = detail["task"]
        plan = client.get(f"{url}/plans").json()["plans"][0]
        summary = detail["input_summary"]
        ack = {"code": "no_sections", "resolution_policy": "ACKNOWLEDGE", "planning_blocking": False,
               "draft_blocking": False, "message": "旧稿无小节"}
        acknowledged = {**ack, "code": "title_source_conflict", "resolved_at": "2025-01-01T00:00:00Z",
                        "resolved_by": "operator", "resolution_action": "ACKNOWLEDGE"}
        report = summary["preflight_report"]
        report["findings"].extend([ack, acknowledged])
        report["ruleset_version"] = "preflight_rules.v0.3-host-structure-advice"
        summary["warnings"].append({"code": "no_sections", "message": ack["message"]})
        raw = json.dumps(summary)
        conn = app.state.repository.connection
        with conn:
            conn.execute("UPDATE tasks SET input_summary_json = ? WHERE id = ?", (raw, task["id"]))

        detail = client.get(url).json()
        assert conn.execute("SELECT input_summary_json FROM tasks WHERE id = ?", (task["id"],)).fetchone()[0] == raw
        assert detail["task"] == initial and detail["review_path"] == f'/tasks/{task["id"]}'
        findings = detail["input_summary"]["preflight_report"]["findings"]
        assert ack not in findings and acknowledged in findings
        assert "no_sections" not in {w["code"] for w in detail["input_summary"]["warnings"]}
        original_images = [f for f in findings if f["code"] == "source_image_requires_import"]
        assert len(original_images) == 2
        params = {"plan_id": plan["id"], "plan_revision": plan["revision"], "content_revision": 0}
        for index, finding in enumerate(original_images):
            blocked = client.get(f"{url}/clipboard", params=params, headers={"X-Local-Intent": "local-operator"})
            assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "source_image_not_controlled"
            upload = client.post(f"{url}/preflight/findings/source_image_requires_import/replace-asset",
                                 data={"expected_task_version": detail["task"]["version"], "block_id": finding["block_id"]},
                                 files={"image_file": (f"{index}.png", _png_bytes(color=(100, index, 30)), "image/png")})
            assert upload.status_code == 200, upload.text
            detail = upload.json()
            assert detail == client.get(url).json() and detail["review_path"] == f'/tasks/{task["id"]}'
        assert detail["task"]["selected_plan_id"] == plan["id"]
        assert client.get(f"{url}/clipboard", params=params, headers={"X-Local-Intent": "local-operator"}).status_code == 200
        readiness = client.get(f"{url}/publication-readiness").json()
        assert "cover_asset_not_controlled" in {b["code"] for b in readiness["blockers"]}
        assert not any(b["action"] == "acknowledge_preflight" for b in readiness["blockers"])
        assert not any(e["event_type"] == "preflight_acknowledged" for e in app.state.repository.list_audit_events(task["id"]))


def test_frozen_legacy_report_is_not_projected_or_rewritten(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "frozen-report.db"))
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        url = f'/api/v1/article-tasks/{task["id"]}'
        summary = client.get(url).json()["input_summary"]
        summary["preflight_report"]["findings"].append({"code": "no_sections", "resolution_policy": "ACKNOWLEDGE",
                                                        "planning_blocking": False, "draft_blocking": False})
        summary["preflight_report"]["draft_creation_allowed"] = False
        raw = json.dumps(summary)
        conn = app.state.repository.connection
        with conn:
            conn.execute("UPDATE tasks SET input_summary_json = ? WHERE id = ?", (raw, task["id"]))
        # A new freeze of an old working copy hashes the current background report.
        projected = client.get(url).json()["input_summary"]
        assert projected != summary
        revision = _freeze_publication(client, task)["revision"]
        assert revision["preflight_report_hash"] == hash_json(projected["preflight_report"])
        assert client.get(url).json()["input_summary"] == projected
        before = client.get(f'/api/v1/publication-revisions/{revision["id"]}').json()
        # Simulate a task already frozen by a legacy installation. Reads must leave it alone.
        with conn:
            conn.execute("UPDATE tasks SET input_summary_json = ? WHERE id = ?", (raw, task["id"]))
        assert client.get(url).json()["input_summary"] == summary
        assert conn.execute("SELECT input_summary_json FROM tasks WHERE id = ?", (task["id"],)).fetchone()[0] == raw
        assert client.get(f'/api/v1/publication-revisions/{revision["id"]}').json() == before


def test_unknown_legacy_hint_never_becomes_a_requirement_but_explicit_blocker_survives(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "future-hint.db"))
    with TestClient(app) as client:
        task = client.post("/api/v1/article-tasks",
                           files={"markdown_file": ("note.md", b"# Note\n\nText.", "text/markdown")}).json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        assert submit_fixture(client, url, task["version"]).status_code == 202
        detail = client.get(url).json()
        plan_id = detail["task"]["selected_plan_id"]
        slots = f"{url}/plans/{plan_id}/image-slots"
        for item in client.get(slots).json()["items"]:
            assert client.post(f'{slots}/{item["image_slot_id"]}/skip',
                               json={"expected_image_revision": item["state"]["image_revision"]}).status_code == 200
        detail = client.get(url).json()
        hint = {"code": "other_editorial_note", "resolution_policy": "ACKNOWLEDGE", "message": "后台提示",
                "planning_blocking": False, "draft_blocking": False}
        def seed(summary):
            with app.state.repository.connection as conn:
                conn.execute("UPDATE tasks SET input_summary_json = ? WHERE id = ?", (json.dumps(summary), task["id"]))
        summary = detail["input_summary"]
        summary["preflight_report"]["findings"].append(hint)
        seed(summary)
        readiness = client.get(f"{url}/publication-readiness").json()
        assert [b["code"] for b in readiness["blockers"]] == ["cover_asset_not_controlled"]
        cover = client.post(f"{url}/preflight/findings/missing_cover/replace-asset",
                            data={"expected_task_version": detail["task"]["version"]},
                            files={"image_file": ("cover.png", _png_bytes(1080, 864), "image/png")})
        assert cover.status_code == 200
        detail = cover.json()
        summary = detail["input_summary"]
        report = summary["preflight_report"]
        assert report["draft_creation_allowed"] and hint in report["findings"]
        # An old installation cached False solely because of the policy name.
        report["draft_creation_allowed"] = False
        seed(summary)
        assert client.get(f"{url}/publication-readiness").json()["ready"]
        report["findings"][-1]["draft_blocking"] = True
        seed(summary)
        blockers = client.get(f"{url}/publication-readiness").json()["blockers"]
        assert [(b["resource_id"], b["action"]) for b in blockers] == [("other_editorial_note", "edit_source")]
        bypass = client.post(f"{url}/preflight/findings/other_editorial_note/acknowledge",
                             json={"expected_task_version": detail["task"]["version"]})
        assert bypass.status_code == 422 and bypass.json()["error"]["code"] == "finding_not_acknowledgeable"


@pytest.mark.parametrize("policy,code", [("HARD_BLOCK", "sensitive_credentials"), ("EDIT_SOURCE", "heading_level_jump")])
def test_working_clipboard_keeps_legacy_source_blockers(tmp_path: Path, policy: str, code: str) -> None:
    app = create_app(str(tmp_path / "legacy-body-gate.db"))
    with TestClient(app) as client:
        task = client.post("/api/v1/article-tasks",
                           files={"markdown_file": ("old.md", b"# Old article\n\nText.", "text/markdown")}).json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        assert submit_fixture(client, url, task["version"]).status_code == 202
        plan = client.get(f"{url}/plans").json()["plans"][0]
        summary = client.get(url).json()["input_summary"]
        report = summary["preflight_report"]
        report["findings"].append({"code": code, "message": "需要修改原稿", "resolution_policy": policy,
                                   "planning_blocking": True, "draft_blocking": True})
        report.update(status="BLOCK" if policy == "HARD_BLOCK" else "REVIEW", planning_allowed=False)
        with app.state.repository.connection as conn:
            conn.execute("UPDATE tasks SET input_summary_json = ? WHERE id = ?", (json.dumps(summary), task["id"]))
        params = {"plan_id": plan["id"], "plan_revision": plan["revision"], "content_revision": 0}
        copy = client.get(f"{url}/clipboard", params=params, headers={"X-Local-Intent": "local-operator"})
        assert copy.status_code == 409
        assert copy.json()["error"]["details"]["blockers"][0]["action"] == "edit_source"
        assert copy.json()["error"]["details"]["blockers"][0]["resource_id"] == code


def test_replace_cover_and_source_image_resolves_findings_without_mutating_markdown(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "preflight-replacements.db"))
    with TestClient(app) as client:
        markdown = """---
title: 资产替换测试
cover: https://picsum.photos/900/383
---
# 资产替换测试

## 正文

![章节占位图](https://picsum.photos/800/400?random=1)
"""
        created = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("replacement.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()
        task = created["task"]
        report = created["input_summary"]["preflight_report"]
        image_finding = next(item for item in report["findings"] if item["code"] == "placeholder_image")

        cover = client.post(
            f'/api/v1/article-tasks/{task["id"]}/preflight/findings/placeholder_cover/replace-asset',
            headers={"X-Operator-Id": "operator"},
            data={"expected_task_version": task["version"]},
            files={"image_file": ("cover.png", _png_bytes(1080, 864), "image/png")},
        )
        assert cover.status_code == 200
        cover_payload = cover.json()
        assert cover_payload["input_summary"]["preflight_report"]["draft_creation_allowed"] is False

        body_image = client.post(
            f'/api/v1/article-tasks/{task["id"]}/preflight/findings/placeholder_image/replace-asset',
            headers={"X-Operator-Id": "operator"},
            data={
                "expected_task_version": cover_payload["task"]["version"],
                "block_id": image_finding["block_id"],
            },
            files={"image_file": ("body.png", _png_bytes(), "image/png")},
        )
        assert body_image.status_code == 200
        body_payload = body_image.json()
        resolved_report = body_payload["input_summary"]["preflight_report"]
        assert resolved_report["draft_creation_allowed"] is True
        resolved_image = next(item for item in resolved_report["findings"] if item["code"] == "placeholder_image")
        assert resolved_image["resolution_action"] == "REPLACE_ASSET"
        content_url = resolved_image["resolution_evidence"]["content_url"]
        assert client.get(content_url).status_code == 200
        stored = app.state.repository.get_task(task["id"])
        assert stored["markdown"] == markdown
        assert "picsum.photos" in stored["normalized_markdown"]

        generated = submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', body_payload["task"]["version"])
        assert generated.status_code == 202
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        preview = client.get(plan["preview_url"])
        assert preview.status_code == 200
        assert content_url in preview.text
        assert "SOURCE IMAGE · WAITING" not in preview.text
        events = app.state.repository.list_audit_events(task["id"])
        assert [item["event_type"] for item in events].count("preflight_asset_replaced") == 2


def test_replace_preflight_asset_rejects_small_image_and_keeps_finding_open(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "preflight-small-image.db"))
    with TestClient(app) as client:
        markdown = """# 小图测试

## 正文

内容。
"""
        created = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("small.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()
        response = client.post(
            f'/api/v1/article-tasks/{created["task"]["id"]}/preflight/findings/missing_cover/replace-asset',
            data={"expected_task_version": created["task"]["version"]},
            files={"image_file": ("small.png", _png_bytes(320, 180), "image/png")},
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "image_too_small"
        detail = client.get(f'/api/v1/article-tasks/{created["task"]["id"]}').json()
        finding = next(
            item for item in detail["input_summary"]["preflight_report"]["findings"]
            if item["code"] == "missing_cover"
        )
        assert finding.get("resolved_at") is None


def test_working_clipboard_copies_latest_body_without_cover_or_freezing(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "working-clipboard.db"), image_provider=MockImageProvider())
    with TestClient(app) as client:
        markdown = """# 编辑页标题不随正文复制

先明确目标，再核对证据，最后形成行动清单。

## 行动路径

1. 确定目标
2. 倒推能力
3. 开始行动

![原稿流程照片](original.jpg)
"""
        created = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("working.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()
        task = created["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        source = next(
            item for item in created["input_summary"]["preflight_report"]["findings"]
            if item["code"] == "source_image_requires_import"
        )
        assert submit_fixture(client, f"{url}", task["version"]).status_code == 202
        plan = client.get(f"{url}/plans").json()["plans"][0]
        task = client.get(url).json()["task"]
        editor = client.get(f"{url}/content-editor").json()
        params = {"plan_id": plan["id"], "plan_revision": plan["revision"], "content_revision": editor["revision"]}
        intent = {"X-Local-Intent": "local-operator"}
        assert client.get(f"{url}/clipboard", params=params).status_code == 403
        blocked = client.get(f"{url}/clipboard", params=params, headers=intent)
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "source_image_not_controlled"
        assert "原稿流程照片" in blocked.json()["error"]["message"]

        imported = client.post(
            f"{url}/preflight/findings/source_image_requires_import/replace-asset",
            data={"expected_task_version": task["version"], "block_id": source["block_id"]},
            files={"image_file": ("body.png", _png_bytes(), "image/png")},
        )
        assert imported.status_code == 200
        slot_url = f'{url}/plans/{plan["id"]}/image-slots'
        slots = client.get(slot_url).json()["items"]
        assert slots and all(slot["state"]["status"] == "planned" for slot in slots)
        original_only = client.get(f"{url}/clipboard", params=params, headers=intent)
        assert original_only.status_code == 200, original_only.text[:500]
        original_payload = original_only.json()
        assert original_payload["cover_url"] is None
        assert 'alt="原稿流程照片"' in original_payload["html"]
        assert "data:image/png;base64," in original_payload["html"]
        assert "编辑页标题不随正文复制" not in original_payload["html"]
        assert "image-slot-anchor" not in original_payload["html"]
        assert client.get(slot_url).json()["items"] == slots
        assert client.get(f"{url}/publication-readiness").json()["ready"] is False

        item = slots[0]
        candidate_url = f'{slot_url}/{item["image_slot_id"]}'
        generated = client.post(
            f"{candidate_url}/generate", json={"mode": "start", "expected_image_revision": 1},
        ).json()["image_slot"]
        candidate_id = generated["candidates"][0]["id"]
        still_original = client.get(f"{url}/clipboard", params=params, headers=intent).json()
        assert still_original["image_count"] == original_payload["image_count"]
        assert client.post(
            f"{candidate_url}/candidates/{candidate_id}/accept",
            json={"expected_image_revision": generated["image_revision"], "text_verified": True},
        ).status_code == 200

        paragraph = next(item for item in editor["blocks"] if item["type"] == "paragraph")
        edited = client.patch(f"{url}/content-editor", json={
            "expected_revision": editor["revision"], "target": "block",
            "block_id": paragraph["block_id"], "content": "刚编辑并保存的最新版正文。",
        })
        assert edited.status_code == 200
        assert client.get(f"{url}/clipboard", params=params, headers=intent).status_code == 409
        params["content_revision"] = edited.json()["revision"]
        before = client.get(url).json()["task"]
        audit_before = app.state.repository.list_audit_events(task["id"])
        copied = client.get(f"{url}/clipboard", params=params, headers=intent)
        assert copied.status_code == 200, copied.text[:500]
        payload = copied.json()
        assert "刚编辑并保存的最新版正文。" in payload["html"]
        assert "刚编辑并保存的最新版正文。" in payload["text"]
        assert payload["image_count"] == original_payload["image_count"] + 1
        assert client.get(url).json()["task"] == before
        assert app.state.repository.list_audit_events(task["id"]) == audit_before
        assert not app.state.repository.list_publication_revisions(task["id"])


def test_publication_freeze_is_immutable_idempotent_and_locks_editing(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "publication-freeze.db"))
    with TestClient(app) as client:
        task, plan = _prepare_publication_ready_task(client)
        source_before = app.state.repository.get_task(task["id"])["source_hash"]
        normalized_before = app.state.repository.get_task(task["id"])["normalized_hash"]
        readiness = client.get(f'/api/v1/article-tasks/{task["id"]}/publication-readiness')
        assert readiness.status_code == 200
        assert readiness.json()["ready"] is True
        assert set(readiness.json()["checks"].values()) == {"pass"}

        frozen = _freeze_publication(client, task)
        revision = frozen["revision"]
        frozen_task = frozen["task"]
        assert revision["lifecycle_status"] == "active"
        assert frozen_task["status"] == "publication_frozen"
        assert frozen_task["active_publication_revision_id"] == revision["id"]
        assert revision["compatibility_report"]["status"] == "pass"
        assets = app.state.repository.list_publication_assets(revision["id"])
        assert assets
        assert all(item["output_sha256"] for item in assets)

        preview = client.get(revision["preview_url"])
        assert preview.status_code == 200
        assert "三步完成志愿核对" in preview.text
        assert len(preview.content) > 1000
        assert "asset://" not in preview.text
        assert "/api/v1/brand-assets/current/content" not in preview.text
        assert app.state.repository.get_task(task["id"])["source_hash"] == source_before
        assert app.state.repository.get_task(task["id"])["normalized_hash"] == normalized_before

        replay = _freeze_publication(client, task)
        assert replay["revision"]["id"] == revision["id"]
        assert len(client.get(f'/api/v1/article-tasks/{task["id"]}/publication-revisions').json()["items"]) == 1

        locked = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/slots/{plan["slots"][0]["slot_id"]}',
            json={
                "variant": plan["slots"][0]["fallback_variant"],
                "expected_plan_revision": plan["revision"],
                "reason": "operator_manual_switch",
            },
        )
        assert locked.status_code == 409
        assert locked.json()["error"]["code"] == "publication_revision_locked"


def test_publication_gate_detects_tampered_selected_asset(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "publication-asset-integrity.db"))
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        cover = next(
            item
            for item in app.state.repository.list_preflight_asset_replacements(task["id"])
            if item["asset_role"] == "cover"
        )
        cover_path, _ = app.state.repository.get_preflight_asset(cover["id"])
        cover_path.write_bytes(_png_bytes(1080, 864, (190, 70, 50)))

        readiness = client.get(f'/api/v1/article-tasks/{task["id"]}/publication-readiness')
        assert readiness.status_code == 200
        assert readiness.json()["ready"] is False
        assert "selected_asset_hash_mismatch" in {item["code"] for item in readiness.json()["blockers"]}


def test_continue_editing_supersedes_revision_and_reopens_working_copy(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "publication-continue.db"))
    with TestClient(app) as client:
        task, plan = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task)
        revision = frozen["revision"]
        continued = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/continue-editing',
            headers={"X-Operator-Id": "operator"},
            json={"expected_task_version": frozen["task"]["version"]},
        )
        assert continued.status_code == 200
        reopened = continued.json()["task"]
        assert reopened["status"] == "plan_selected"
        assert reopened["active_publication_revision_id"] is None
        assert client.get(f'/api/v1/publication-revisions/{revision["id"]}').json()["lifecycle_status"] == "superseded"

        changed = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/slots/{plan["slots"][0]["slot_id"]}',
            json={
                "variant": plan["slots"][0]["fallback_variant"],
                "expected_plan_revision": plan["revision"],
                "reason": "operator_manual_switch",
            },
        )
        assert changed.status_code == 200


def test_mock_draft_success_is_idempotent_and_occupies_explicit_slot(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "mock-draft-success.db"))
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        assert app.state.repository.list_recent_component_summaries("default", 5) == []
        frozen = _freeze_publication(client, task)
        revision = frozen["revision"]
        assert len(app.state.repository.list_recent_component_summaries("default", 5)) == 1
        request = {
            "expected_task_version": frozen["task"]["version"],
            "draft_slot": "primary",
            "simulation_mode": "success",
        }
        created = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/draft-operations',
            headers={"Idempotency-Key": "mock-success", "X-Operator-Id": "operator"},
            json=request,
        )
        assert created.status_code == 200
        operation = created.json()["operation"]
        assert operation["provider"] == "mock"
        assert operation["status"] == "succeeded"
        assert operation["media_id"].startswith("MOCK_MEDIA_")
        assert created.json()["task"]["status"] == "mock_draft_created"
        history = app.state.repository.list_recent_component_summaries("default", 5)
        assert len(history) == 1
        frozen_plan = app.state.repository.get_publication_revision(revision["id"])["visual_plan"]
        assert history[0]["components"] == [
            {"component_type": slot["component_type"], "variant": slot["variant"]}
            for slot in frozen_plan["slots"]
        ]
        assert history[0]["visual_signature"]["schema_version"] == "article_visual_signature.v0.1"
        assert history[0]["visual_signature"]["article_theme"] == frozen_plan["visual_system"]
        assert "title" not in history[0]["visual_signature"]

        replay = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/draft-operations',
            headers={"Idempotency-Key": "mock-success", "X-Operator-Id": "operator"},
            json=request,
        )
        assert replay.status_code == 200
        assert replay.json()["operation"]["id"] == operation["id"]
        continued = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/continue-editing',
            json={"expected_task_version": created.json()["task"]["version"]},
        )
        reopened = continued.json()["task"]
        refrozen = _freeze_publication(client, reopened, "freeze-second")
        assert refrozen["revision"]["suggested_draft_slot"] == "draft-2"
        assert len(app.state.repository.list_recent_component_summaries("default", 5)) == 1
        wrong_slot = client.post(
            f'/api/v1/publication-revisions/{refrozen["revision"]["id"]}/draft-operations',
            headers={"Idempotency-Key": "wrong-slot"},
            json={
                "expected_task_version": refrozen["task"]["version"],
                "draft_slot": "primary",
                "simulation_mode": "success",
            },
        )
        assert wrong_slot.status_code == 409


def test_repository_startup_backfills_missing_frozen_visual_history(tmp_path: Path) -> None:
    database_path = tmp_path / "history-backfill.db"
    app = create_app(str(database_path))
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task, key="freeze-for-history-backfill")
        frozen_theme = app.state.repository.get_publication_revision(
            frozen["revision"]["id"]
        )["visual_plan"]["visual_system"]

    repository = app.state.repository
    repository.connection.execute(
        "DELETE FROM recent_article_component_summaries WHERE task_id = ?",
        (task["id"],),
    )
    repository.connection.commit()
    assert repository.list_recent_component_summaries("default", 5) == []
    repository.connection.close()

    reopened_app = create_app(str(database_path))
    history = reopened_app.state.repository.list_recent_component_summaries("default", 5)
    assert len(history) == 1
    assert history[0]["visual_system"] == frozen_theme
    assert history[0]["visual_signature"]["schema_version"] == "article_visual_signature.v0.1"
    reopened_app.state.repository.connection.close()


def test_mock_draft_fail_once_retry_and_unknown_resolution(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VISUAL_DIRECTOR_ENABLE_MOCK_FAILURES", "1")
    app = create_app(str(tmp_path / "mock-draft-failures.db"))
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task)
        revision = frozen["revision"]
        failed = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/draft-operations',
            headers={"Idempotency-Key": "mock-fail-once"},
            json={
                "expected_task_version": frozen["task"]["version"],
                "draft_slot": "primary",
                "simulation_mode": "fail_once",
            },
        ).json()
        assert failed["operation"]["status"] == "failed"
        retried = client.post(
            f'/api/v1/draft-operations/{failed["operation"]["id"]}/retry',
            headers={"Idempotency-Key": "mock-retry"},
            json={
                "expected_task_version": failed["task"]["version"],
                "expected_operation_version": failed["operation"]["version"],
            },
        )
        assert retried.status_code == 200
        assert retried.json()["operation"]["status"] == "succeeded"

        continued = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/continue-editing',
            json={"expected_task_version": retried.json()["task"]["version"]},
        ).json()["task"]
        refrozen = _freeze_publication(client, continued, "freeze-unknown")
        unknown = client.post(
            f'/api/v1/publication-revisions/{refrozen["revision"]["id"]}/draft-operations',
            headers={"Idempotency-Key": "mock-unknown"},
            json={
                "expected_task_version": refrozen["task"]["version"],
                "draft_slot": "draft-2",
                "simulation_mode": "unknown",
            },
        ).json()
        assert unknown["operation"]["status"] == "unknown"
        blocked = client.post(
            f'/api/v1/publication-revisions/{refrozen["revision"]["id"]}/continue-editing',
            json={"expected_task_version": unknown["task"]["version"]},
        )
        assert blocked.status_code == 409
        resolved = client.post(
            f'/api/v1/draft-operations/{unknown["operation"]["id"]}/resolve-unknown',
            headers={"Idempotency-Key": "resolve-unknown", "X-Operator-Id": "operator"},
            json={
                "expected_task_version": unknown["task"]["version"],
                "expected_operation_version": unknown["operation"]["version"],
                "outcome": "confirmed_not_created",
                "evidence": "运营已核对后台草稿箱，确认不存在对应草稿。",
            },
        )
        assert resolved.status_code == 200
        assert resolved.json()["operation"]["status"] == "failed"
        assert resolved.json()["operation"]["last_error"]["retryable"] is True


def test_host_planner_returns_one_switchable_visual_system(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "host.db"))
    with TestClient(app) as client:
        markdown = """---
title: 三步完成升学判断
article_type: tutorial_steps
---
# 三步完成升学判断

先明确目标，再核对证据，最后形成行动清单。

## 行动路径

1. 明确目标院校
2. 核对官方位次
3. 形成志愿梯度

> 志愿表不是一次凭感觉排序，而是一组需要逐项验证的决策。
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("intelligent.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()["task"]
        generated = submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        assert generated.status_code == 202
        assert generated.json()["planner_call_count"] == 0

        payload = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()
        plans = payload["plans"]
        assert payload["comparison"]["shared_structure"] is True
        assert len(plans) == 1
        assert plans[0]["visual_system"] in {
            "light_reading", "warm_humanist", "youth_campus",
            "editorial_contrast", "structured_grid", "future_tech",
            "oriental_archive", "vintage_press", "pop_poster",
            "natural_atlas", "business_review", "cinematic_story",
        }
        assert len({plan["structure_fingerprint"] for plan in plans}) == 1
        assert all(plan["planner_metadata"]["planner_call_count"] == 0 for plan in plans)
        assert all(plan["planner_metadata"]["provider"] == "host_agent" for plan in plans)

        def semantic_slots(plan: dict) -> list[tuple]:
            return [
                (
                    slot["slot_id"],
                    slot["component_type"],
                    slot["anchor_block_id"],
                    tuple(slot["consume_block_ids"]),
                    slot["semantic_role"],
                )
                for slot in plan["slots"]
            ]

        assert semantic_slots(plans[0])
        assert {item["value"] for item in plans[0]["visual_system_metadata"]["available_visual_systems"]} == set(VISUAL_SYSTEM_ORDER)
        assert plans[0]["visual_system_metadata"]["switch_requires_planner_call"] is False


def test_switch_single_slot_create_revision_undo_once_and_audit(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "revisions.db"))
    with TestClient(app) as client:
        markdown = """---
title: 三步规划
article_type: tutorial_steps
---
# 三步规划

先确定目标，再开始行动。

## 三步行动路径

1. 确定目标
2. 倒推能力
3. 主动学习
"""
        created = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("sample.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{created["id"]}', created["version"])
        plan = client.get(f'/api/v1/article-tasks/{created["id"]}/plans').json()["plans"][0]
        slot = next(item for item in plan["slots"] if item["component_type"] == "logic_path")
        original_hash = plan["preview_content_hash"]
        original_source_hash = app.state.repository.get_task(created["id"])["source_hash"]

        changed = client.patch(
            f'/api/v1/article-tasks/{created["id"]}/plans/{plan["id"]}/slots/{slot["slot_id"]}',
            json={
                "variant": slot["fallback_variant"],
                "expected_plan_revision": 1,
                "reason": "operator_manual_switch",
            },
        )
        assert changed.status_code == 200
        assert changed.json()["revision"] == 2
        assert changed.json()["planner_called"] is False
        assert changed.json()["preview_content_hash"] != original_hash
        assert changed.json()["plan"]["revision"] == 2
        assert changed.json()["plan"]["preview_url"] == changed.json()["preview_url"]
        assert changed.json()["plan"]["slots"][0]["variant_options"]
        assert app.state.repository.get_task(created["id"])["source_hash"] == original_source_hash

        revisions = client.get(
            f'/api/v1/article-tasks/{created["id"]}/plans/{plan["id"]}/revisions'
        ).json()["items"]
        assert [item["revision"] for item in revisions] == [2, 1]

        restored = client.post(
            f'/api/v1/article-tasks/{created["id"]}/plans/{plan["id"]}/undo',
            json={"expected_plan_revision": 2},
        )
        assert restored.status_code == 200
        assert restored.json()["revision"] == 3
        assert restored.json()["preview_content_hash"] == original_hash
        assert restored.json()["can_undo"] is False
        assert restored.json()["plan"]["revision"] == 3
        assert restored.json()["plan"]["preview_url"] == restored.json()["preview_url"]

        repeated = client.post(
            f'/api/v1/article-tasks/{created["id"]}/plans/{plan["id"]}/undo',
            json={"expected_plan_revision": 3},
        )
        assert repeated.status_code == 409
        assert repeated.json()["error"]["code"] == "nothing_to_undo"

        events = app.state.repository.list_audit_events(created["id"])
        event_types = [event["event_type"] for event in events]
        assert "component_variant_switched" in event_types
        assert "plan_change_undone" in event_types


@pytest.mark.parametrize("bundled", [False, True], ids=["legacy-theme", "bundled-theme"])
def test_switch_whole_theme_preserves_structure_images_and_supports_undo(tmp_path: Path, bundled: bool) -> None:
    app = create_app(str(tmp_path / "theme-switch.db"), image_provider=MockImageProvider())
    with TestClient(app) as client:
        markdown = """---
title: 主题切换测试
article_type: tutorial_steps
---
# 主题切换测试

## 三步行动

1. 确定目标
2. 核对依据
3. 开始行动

> 每一步都需要留下可复核证据。

| 时间 | 地点 | 记录 |
| --- | --- | --- |
| 周六 | 公园 | 步行 |
| 周日 | 图书馆 | 阅读 |
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("theme.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        original = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        image_list = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{original["id"]}/image-slots'
        ).json()
        image_slot = image_list["items"][0]
        generated = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{original["id"]}/image-slots/{image_slot["image_slot_id"]}/generate',
            json={"mode": "start", "expected_image_revision": image_slot["state"]["image_revision"]},
        ).json()["image_slot"]
        generated_candidate_id = generated["candidates"][0]["id"]
        snapshot = generated["candidates"][0]["machine_checks"]["art_direction_snapshot"]
        assert snapshot["visual_system"] == original["visual_system"]
        target = "weekend_fieldnotes" if bundled else next(
            item["value"]
            for item in original["visual_system_metadata"]["available_visual_systems"]
            if item["value"] != original["visual_system"]
        )

        switched = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/plans/{original["id"]}/theme',
            json={
                "visual_system": target,
                "expected_plan_revision": original["revision"],
                "reason": "operator_theme_switch",
            },
        )
        assert switched.status_code == 200, switched.text
        payload = switched.json()
        changed = payload["plan"]
        assert payload["planner_called"] is False
        assert payload["images_regenerated"] is False
        assert changed["id"] == original["id"]
        assert changed["revision"] == original["revision"] + 1
        assert changed["visual_system"] == target
        assert changed["structure_fingerprint"] == original["structure_fingerprint"]
        assert changed["image_slots"] == original["image_slots"]
        if bundled:
            preview = client.get(changed["preview_url"])
            assert preview.status_code == 200
            assert 'data-theme-grammar="weekend-fieldnotes-notebook-table"' in preview.text
        switched_images = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{original["id"]}/image-slots'
        ).json()
        preserved = switched_images["items"][0]["state"]["candidates"][0]
        assert preserved["id"] == generated_candidate_id
        assert preserved["theme_compatibility"]["generated_visual_system"] == original["visual_system"]
        assert preserved["theme_compatibility"]["target_visual_system"] == target
        assert preserved["theme_compatibility"]["level"] in {"compatible", "partial", "incompatible"}

        undone = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{original["id"]}/undo',
            json={"expected_plan_revision": changed["revision"]},
        )
        assert undone.status_code == 200
        restored = undone.json()["plan"]
        assert restored["visual_system"] == original["visual_system"]
        assert restored["revision"] == changed["revision"] + 1
        restored_images = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{original["id"]}/image-slots'
        ).json()
        assert restored_images["items"][0]["state"]["candidates"][0]["theme_compatibility"]["level"] == "compatible"
        events = app.state.repository.list_audit_events(task["id"])
        assert "visual_theme_switched" in [event["event_type"] for event in events]


def test_confirmed_theme_history_avoids_immediately_previous_theme(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "history.db"))
    repository = app.state.repository
    repository.record_confirmed_component_summary(
        account_id="default",
        task_id="confirmed-1",
        components=[{"component_type": "logic_path", "variant": "warm_route_nodes"}],
        visual_system="light_reading",
    )
    repository.record_confirmed_component_summary(
        account_id="default",
        task_id="confirmed-2",
        components=[{"component_type": "logic_path", "variant": "warm_route_nodes"}],
        visual_system="light_reading",
    )

    with TestClient(app) as client:
        markdown = """# 三步历史测试

## 行动路径

1. 确定目标
2. 倒推能力
3. 主动学习
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("history.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        plans = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"]
        assert len(plans) == 1
        assert plans[0]["visual_system"] != "light_reading"
        assert plans[0]["visual_system_metadata"]["previous_visual_system"] == "light_reading"
        logic_slots = [
            slot
            for plan in plans
            for slot in plan["slots"]
            if slot["component_type"] == "logic_path"
        ]
        assert logic_slots
        assert all(slot["history_evidence"]["selected_variant"] == slot["variant"] for slot in logic_slots)


@pytest.mark.parametrize("stored_mode", [None, "mock", "images_api"])
def test_workbench_without_image_api_does_not_generate_placeholder_after_host_import(
    tmp_path: Path, monkeypatch, stored_mode: str | None,
) -> None:
    for key in ("VISUAL_DIRECTOR_IMAGE_PROVIDER", "IMAGE_API_KEY", "AGNES_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    env_file = tmp_path / "image.env"
    if stored_mode:
        env_file.write_text(f"VISUAL_DIRECTOR_IMAGE_PROVIDER={stored_mode}\n", encoding="utf-8")
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(env_file))
    app = create_app(str(tmp_path / "no-image-api.db"))
    with TestClient(app) as client:
        settings = client.get("/api/v1/settings/image-provider").json()["settings"]
        assert settings["mode"] == ("images_api" if stored_mode == "images_api" else "manual")
        assert settings["real_generation_available"] is False
        source = "# 公众号文章\n\n## 行动路径\n\n1. 确定目标\n2. 倒推能力\n3. 开始行动\n"
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("article.md", source.encode(), "text/markdown")},
        ).json()["task"]
        task_url = f'/api/v1/article-tasks/{task["id"]}'
        submit_fixture(client, f"{task_url}", task["version"])
        plan = client.get(f"{task_url}/plans").json()["plans"][0]
        url = f'{task_url}/plans/{plan["id"]}'
        request = client.get(f"{url}/host-image-context").json()["requests"][0]
        slot = f'{url}/image-slots/{request["image_slot_id"]}'
        imported = client.post(
            f"{slot}/host-import",
            data={key: str(request[key]) for key in ("request_id", "expected_plan_revision", "expected_image_revision")},
            files={"image_file": ("host.png", _png_bytes(), "image/png")},
        )
        assert imported.status_code == 200, imported.text
        image_state = imported.json()["image_slot"]
        assert [candidate["provider"] for candidate in image_state["candidates"]] == ["host_agent"]
        blocked = client.post(f"{slot}/generate", json={
            "mode": "regenerate", "expected_image_revision": image_state["image_revision"],
        })
        assert blocked.status_code == 422
        assert blocked.json()["error"]["code"] == "image_api_not_configured"
        workspace = client.get(f"{url}/image-slots").json()
        assert workspace["real_generation_available"] is False
        after = next(item["state"] for item in workspace["items"] if item["image_slot_id"] == request["image_slot_id"])
        assert after["image_revision"] == image_state["image_revision"]
        assert after["selected_candidate_id"] == image_state["selected_candidate_id"]
        assert [item["id"] for item in after["candidates"]] == [image_state["candidates"][0]["id"]]
        before = client.get(f"{url}/cover-candidates").json()
        assert before["real_generation_available"] is False
        version = client.get(task_url).json()["task"]["version"]
        response = client.post(f"{url}/cover-candidates/generate", json={"expected_task_version": version})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "image_api_not_configured"
        assert client.get(f"{url}/cover-candidates").json()["candidates"] == before["candidates"]


def test_mock_image_candidate_generate_accept_regenerate_skip_and_replace(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "images.db"), image_provider=MockImageProvider())
    with TestClient(app) as client:
        markdown = """# 三步配图测试

## 行动路径

1. 确定目标
2. 倒推能力
3. 开始行动
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("images.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        detail = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
        plans = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"]
        selected = plans[0]
        assert detail["selected_plan_id"] == selected["id"]

        listed = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{selected["id"]}/image-slots'
        )
        assert listed.status_code == 200
        item = listed.json()["items"][0]
        assert item["state"]["status"] == "planned"
        assert item["state"]["image_revision"] == 1

        generated = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{selected["id"]}/image-slots/{item["image_slot_id"]}/generate',
            json={"mode": "start", "expected_image_revision": 1},
        )
        assert generated.status_code == 200
        state = generated.json()["image_slot"]
        assert generated.json()["provider_mode"] == "mock"
        assert state["status"] == "generated"
        assert state["image_revision"] == 2
        assert len(state["candidates"]) == 1
        first_candidate = state["candidates"][0]
        assert first_candidate["provider"] == "mock"
        assert first_candidate["raw_content_url"]
        image_response = client.get(first_candidate["content_url"])
        assert image_response.status_code == 200
        assert image_response.headers["content-type"].startswith("image/png")
        raw_response = client.get(first_candidate["raw_content_url"])
        assert raw_response.status_code == 200
        assert raw_response.content == image_response.content

        verification_blocked = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{selected["id"]}/image-slots/{item["image_slot_id"]}/candidates/{first_candidate["id"]}/accept',
            json={"expected_image_revision": 2},
        )
        assert verification_blocked.status_code == 422
        assert verification_blocked.json()["error"]["code"] == "image_text_verification_required"

        accepted = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{selected["id"]}/image-slots/{item["image_slot_id"]}/candidates/{first_candidate["id"]}/accept',
            json={"expected_image_revision": 2, "text_verified": True},
        )
        state = accepted.json()["image_slot"]
        assert state["status"] == "accepted"
        assert state["selected_candidate_id"] == first_candidate["id"]
        assert state["image_revision"] == 3
        accepted_preview = client.get(selected["preview_url"])
        assert first_candidate["content_url"] in accepted_preview.text
        assert f'width="{first_candidate["width"]}"' in accepted_preview.text
        assert f'height="{first_candidate["height"]}"' in accepted_preview.text
        assert "decoding=\"sync\"" in accepted_preview.text

        regenerated = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{selected["id"]}/image-slots/{item["image_slot_id"]}/generate',
            json={"mode": "regenerate", "expected_image_revision": 3},
        )
        state = regenerated.json()["image_slot"]
        assert len(state["candidates"]) == 2
        assert state["selected_candidate_id"] == first_candidate["id"]
        assert state["image_revision"] == 4

        removed_fallback = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{selected["id"]}/image-slots/{item["image_slot_id"]}/generate',
            json={"mode": "fallback", "expected_image_revision": 4},
        )
        assert removed_fallback.status_code == 422

        skipped = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{selected["id"]}/image-slots/{item["image_slot_id"]}/skip',
            json={"expected_image_revision": 4},
        )
        state = skipped.json()["image_slot"]
        assert state["status"] == "skipped"
        assert state["selected_candidate_id"] is None
        assert state["image_revision"] == 5
        skipped_preview = client.get(selected["preview_url"])
        assert f'id="{item["image_slot_id"]}"' not in skipped_preview.text

        replaced = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{selected["id"]}/image-slots/{item["image_slot_id"]}/replace',
            data={"expected_image_revision": "5"},
            files={"image_file": ("replacement.png", image_response.content, "image/png")},
        )
        assert replaced.status_code == 200
        state = replaced.json()["image_slot"]
        assert state["status"] == "replaced"
        assert state["decision"] == "replaced"
        assert state["selected_candidate_id"] is not None
        assert state["image_revision"] == 6
        replaced_candidate = next(
            candidate for candidate in state["candidates"] if candidate["id"] == state["selected_candidate_id"]
        )
        replaced_preview = client.get(selected["preview_url"])
        assert replaced_candidate["content_url"] in replaced_preview.text


def test_image_slot_can_keep_drawing_more_than_three_model_candidates(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "unlimited-image-candidates.db"), image_provider=MockImageProvider())
    with TestClient(app) as client:
        markdown = """# 城市快闪活动复盘

## 四个观察

1. 先识别真实参与者
2. 再观察现场互动
3. 记录内容传播路径
4. 沉淀下一次活动假设
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("unlimited-images.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        slot = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/image-slots'
        ).json()["items"][0]

        image_revision = slot["state"]["image_revision"]
        state = slot["state"]
        for candidate_number in range(1, 6):
            generated = client.post(
                (
                    f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                    f'/image-slots/{slot["image_slot_id"]}/generate'
                ),
                json={
                    "mode": "start" if candidate_number == 1 else "regenerate",
                    "expected_image_revision": image_revision,
                },
            )
            assert generated.status_code == 200
            state = generated.json()["image_slot"]
            image_revision = state["image_revision"]

        assert len(state["candidates"]) == 5
        assert [candidate["candidate_index"] for candidate in state["candidates"]] == [1, 2, 3, 4, 5]


def test_host_agent_image_context_import_and_theme_compatibility(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "host-images.db"), image_provider=ManualImageProvider())
    with TestClient(app) as client:
        markdown = """# 把课程作业整理成作品集

## 四步行动

1. 重新定义问题
2. 保留关键决策
3. 补充真实验证
4. 沉淀结果证据
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("host-images.md", markdown.encode("utf-8"), "text/markdown")},
            data={"article_type": "tutorial_steps"},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]

        context_response = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/host-image-context'
        )
        assert context_response.status_code == 200
        context = context_response.json()
        assert context["schema_version"] == "host_image_generation_context.v0.2"
        assert context["visual_system"] == plan["visual_system"]
        assert context["requests"]
        request = context["requests"][0]
        assert request["expected_plan_revision"] == plan["revision"]
        assert request["expected_image_revision"] == 1
        assert request["prompt"]

        imported = client.post(
            (
                f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                f'/image-slots/{request["image_slot_id"]}/host-import'
            ),
            data={
                "request_id": request["request_id"],
                "expected_plan_revision": str(request["expected_plan_revision"]),
                "expected_image_revision": str(request["expected_image_revision"]),
                "host_name": "codex",
                "host_model": "gpt-image-2",
            },
            files={"image_file": ("host.png", _png_bytes(), "image/png")},
        )
        assert imported.status_code == 200
        state = imported.json()["image_slot"]
        candidate = state["candidates"][-1]
        assert state["selected_candidate_id"] is None
        assert state["decision"] == "pending"
        assert candidate["provider"] == "host_agent"
        assert candidate["model"] == "gpt-image-2"
        receipt = candidate["machine_checks"]["host_generation"]
        assert receipt["request_id"] == request["request_id"]
        assert receipt["host_name"] == "codex"

        fresh_context = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/host-image-context'
        ).json()
        stale_request = fresh_context["requests"][0]
        target_theme = next(
            item["value"]
            for item in plan["visual_system_metadata"]["available_visual_systems"]
            if item["value"] != plan["visual_system"]
        )
        switched_response = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/theme',
            json={
                "visual_system": target_theme,
                "expected_plan_revision": plan["revision"],
                "reason": "product_review",
            },
        )
        assert switched_response.status_code == 200, switched_response.text
        switched_theme_import = client.post(
            (
                f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                f'/image-slots/{stale_request["image_slot_id"]}/host-import'
            ),
            data={
                "request_id": stale_request["request_id"],
                "expected_plan_revision": str(stale_request["expected_plan_revision"]),
                "expected_image_revision": str(stale_request["expected_image_revision"]),
                "host_name": "codex",
                "host_model": "gpt-image-2",
            },
            files={"image_file": ("stale.png", _png_bytes(), "image/png")},
        )
        assert switched_theme_import.status_code == 200
        switched_payload = switched_theme_import.json()
        assert switched_payload["image_slot"]["decision"] == "pending"
        assert switched_payload["theme_compatibility"]["generated_visual_system"] == plan["visual_system"]
        assert switched_payload["theme_compatibility"]["target_visual_system"] == target_theme
        assert switched_payload["theme_compatibility"]["level"] in {
            "compatible",
            "partial",
            "incompatible",
        }
        assert "人工确认" in switched_payload["review_notice"]
        refreshed = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/image-slots'
        ).json()
        refreshed_state = next(
            item["state"]
            for item in refreshed["items"]
            if item["image_slot_id"] == stale_request["image_slot_id"]
        )
        refreshed_candidate = refreshed_state["candidates"][-1]
        assert refreshed_candidate["theme_compatibility"] == switched_payload["theme_compatibility"]


def test_host_agent_image_import_survives_switch_away_and_back(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "host-images-switch-back.db"), image_provider=ManualImageProvider())
    with TestClient(app) as client:
        markdown = """# 把课程作业整理成作品集

## 四步行动

1. 重新定义问题
2. 保留关键决策
3. 补充真实验证
4. 沉淀结果证据
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("host-images.md", markdown.encode("utf-8"), "text/markdown")},
            data={"article_type": "tutorial_steps"},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        request = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/host-image-context'
        ).json()["requests"][0]
        original_theme = plan["visual_system"]
        target_theme = next(
            item["value"]
            for item in plan["visual_system_metadata"]["available_visual_systems"]
            if item["value"] != original_theme
        )
        switched_response = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/theme',
            json={
                "visual_system": target_theme,
                "expected_plan_revision": plan["revision"],
                "reason": "operator_theme_switch",
            },
        )
        assert switched_response.status_code == 200, switched_response.text
        switched = switched_response.json()
        restored = client.patch(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/theme',
            json={
                "visual_system": original_theme,
                "expected_plan_revision": switched["revision"],
                "reason": "operator_theme_switch",
            },
        )
        assert restored.status_code == 200

        imported = client.post(
            (
                f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                f'/image-slots/{request["image_slot_id"]}/host-import'
            ),
            data={
                "request_id": request["request_id"],
                "expected_plan_revision": str(request["expected_plan_revision"]),
                "expected_image_revision": str(request["expected_image_revision"]),
                "host_name": "codex",
                "host_model": "gpt-image-2",
            },
            files={"image_file": ("switch-back.png", _png_bytes(), "image/png")},
        )
        assert imported.status_code == 200
        payload = imported.json()
        assert payload["image_slot"]["decision"] == "pending"
        assert payload["theme_compatibility"]["generated_visual_system"] == original_theme
        assert payload["theme_compatibility"]["target_visual_system"] == original_theme
        assert payload["theme_compatibility"]["level"] == "compatible"


def test_host_agent_can_append_after_selection_without_candidate_limit(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "host-images-continue.db"), image_provider=MockImageProvider())
    with TestClient(app) as client:
        markdown = """# 把复杂行动整理成一条路线

## 四步行动

1. 明确目标
2. 核对信息
3. 执行验证
4. 保存结果
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("host-continue.md", markdown.encode("utf-8"), "text/markdown")},
            data={"article_type": "tutorial_steps"},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        slot = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/image-slots'
        ).json()["items"][0]
        state = slot["state"]
        for candidate_number in range(4):
            state = client.post(
                (
                    f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                    f'/image-slots/{slot["image_slot_id"]}/generate'
                ),
                json={
                    "mode": "start" if candidate_number == 0 else "regenerate",
                    "expected_image_revision": state["image_revision"],
                },
            ).json()["image_slot"]
        selected_id = state["candidates"][0]["id"]
        state = client.post(
            (
                f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                f'/image-slots/{slot["image_slot_id"]}/candidates/{selected_id}/accept'
            ),
            json={"expected_image_revision": state["image_revision"], "text_verified": True},
        ).json()["image_slot"]
        assert state["decision"] == "accepted"
        assert len(state["candidates"]) == 4

        context = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/host-image-context'
        ).json()
        request = next(
            item for item in context["requests"] if item["image_slot_id"] == slot["image_slot_id"]
        )
        assert request["asset_type"] == "body_image"
        assert request["current_decision"] == "accepted"
        assert request["existing_candidate_count"] == 4
        assert request["expected_image_revision"] == state["image_revision"]

        imported = client.post(
            (
                f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                f'/image-slots/{slot["image_slot_id"]}/host-import'
            ),
            data={
                "request_id": request["request_id"],
                "expected_plan_revision": str(request["expected_plan_revision"]),
                "expected_image_revision": str(request["expected_image_revision"]),
                "host_name": "codex",
                "host_model": "gpt-image-2",
            },
            files={"image_file": ("continued.png", _png_bytes(), "image/png")},
        )
        assert imported.status_code == 200, imported.text
        updated = imported.json()["image_slot"]
        assert len(updated["candidates"]) == 5
        assert updated["selected_candidate_id"] == selected_id
        assert updated["decision"] == "accepted"
        assert updated["candidates"][-1]["provider"] == "host_agent"
        assert updated["candidates"][-1]["human_decision"] == "pending"


def test_pixel_style_upgrade_preserves_old_host_requests_and_adopted_body_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = str(tmp_path / "image-style-upgrade.db")
    old_provider = MockImageProvider()
    # Simulate the pre-upgrade candidate pool. The registry tests separately
    # pin the exact legacy prompts, so this exercises real request IDs and data.
    with monkeypatch.context() as old:
        old.delitem(IMAGE_STYLE_MANIFESTS, "pixel_editorial")
        with TestClient(create_app(db, image_provider=old_provider)) as client:
            task_response = client.post(
                "/api/v1/article-tasks",
                files={"markdown_file": ("open-day.md", (
                    "# 社区开放日\n\n## 三步行动\n\n1. 确定入口\n2. 找到体验区\n3. 到休息区停留\n"
                ).encode(), "text/markdown")},
                data={"article_type": "tutorial_steps"},
            )
            assert task_response.status_code == 201, task_response.text
            task = task_response.json()["task"]
            task_url = f'/api/v1/article-tasks/{task["id"]}'
            submit_fixture(client, f"{task_url}", task["version"])
            initial = client.get(f"{task_url}/plans").json()["plans"][0]
            plan_url = f'{task_url}/plans/{initial["id"]}'
            old_plan = client.patch(
                f"{plan_url}/theme",
                json={"visual_system": "pixel_live", "expected_plan_revision": initial["revision"]},
            ).json()["plan"]
            assert old_plan["image_art_direction"]["style_family"] != "pixel_editorial"
            slot = client.get(f"{plan_url}/image-slots").json()["items"][0]
            slot_url = f'{plan_url}/image-slots/{slot["image_slot_id"]}'
            generated = client.post(
                f"{slot_url}/generate",
                json={"mode": "start", "expected_image_revision": slot["state"]["image_revision"]},
            ).json()["image_slot"]
            adopted = generated["candidates"][0]
            accepted = client.post(
                f'{slot_url}/candidates/{adopted["id"]}/accept',
                json={"expected_image_revision": generated["image_revision"], "text_verified": True},
            )
            assert accepted.status_code == 200, accepted.text
            requests = client.get(f"{plan_url}/host-image-context?asset_type=all").json()["requests"]
            body_request = next(r for r in requests if r.get("image_slot_id") == slot["image_slot_id"])
            cover_request = next(r for r in requests if r["asset_type"] == "cover")

    with TestClient(create_app(db, image_provider=MockImageProvider())) as client:
        # Reading an old plan must neither change its art direction nor its issued IDs.
        assert client.get(f"{plan_url}/host-image-context?asset_type=all").json()["requests"] == requests
        current = old_plan
        for theme in ("light_reading", "pixel_live"):
            switched = client.patch(
                f"{plan_url}/theme",
                json={"visual_system": theme, "expected_plan_revision": current["revision"]},
            )
            assert switched.status_code == 200, switched.text
            assert switched.json()["images_regenerated"] is False
            current = switched.json()["plan"]
        assert current["image_art_direction"]["style_family"] == "pixel_editorial"
        new_requests = client.get(f"{plan_url}/host-image-context?asset_type=all").json()["requests"]
        body_requests = [r for r in new_requests if r["asset_type"] == "body_image"]
        assert body_requests and all("阶梯轮廓" in r["prompt"] for r in body_requests)
        assert "editorial pixel art" in next(r["prompt"] for r in new_requests if r["asset_type"] == "cover")

        size = (960, 720) if body_request["aspect_ratio"] == "4:3" else (960, 540)
        returned_body = client.post(
            f"{slot_url}/host-import",
            data={key: str(body_request[key]) for key in ("request_id", "expected_plan_revision", "expected_image_revision")},
            files={"image_file": ("old-body.png", _png_bytes(*size), "image/png")},
        )
        assert returned_body.status_code == 200, returned_body.text
        state = returned_body.json()["image_slot"]
        assert state["selected_candidate_id"] == adopted["id"]
        assert state["candidates"][0]["machine_checks"]["art_direction_snapshot"] == adopted["machine_checks"]["art_direction_snapshot"]
        returned_candidate = state["candidates"][-1]
        assert returned_candidate["human_decision"] == "pending"
        assert returned_candidate["machine_checks"]["art_direction_snapshot"]["style_family"] == old_plan["image_art_direction"]["style_family"]
        returned_cover = client.post(
            f"{plan_url}/cover-candidates/host-import",
            data={key: str(cover_request[key]) for key in ("request_id", "expected_plan_revision", "expected_cover_candidate_count")},
            files={"image_file": ("old-cover.png", _png_bytes(1080, 864), "image/png")},
        )
        assert returned_cover.status_code == 200, returned_cover.text
        assert returned_cover.json()["workspace"]["selected_cover"] is None

        fresh_body = client.post(
            f"{slot_url}/generate",
            json={"mode": "regenerate", "expected_image_revision": state["image_revision"]},
        )
        assert fresh_body.status_code == 200, fresh_body.text
        fresh_state = fresh_body.json()["image_slot"]
        assert fresh_state["selected_candidate_id"] == adopted["id"]
        assert fresh_state["candidates"][-1]["machine_checks"]["art_direction_snapshot"]["style_family"] == "pixel_editorial"
        task_version = client.get(task_url).json()["task"]["version"]
        fresh_cover = client.post(f"{plan_url}/cover-candidates/generate", json={"expected_task_version": task_version})
        assert fresh_cover.status_code == 200, fresh_cover.text
        cover_candidate = fresh_cover.json()["candidate"]
        assert "editorial pixel art" in cover_candidate["provider_prompt"]
        assert (cover_candidate["width"], cover_candidate["height"]) == (1080, 864)


def test_host_agent_cover_context_imports_unselected_candidate(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "host-cover.db"), image_provider=ManualImageProvider())
    with TestClient(app) as client:
        markdown = """# 社区菜市场如何重新连接邻里

## 一次日常更新

市场通过共享厨房、儿童活动与摊主故事重新连接附近居民。
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("host-cover.md", markdown.encode("utf-8"), "text/markdown")},
            data={"article_type": "viewpoint_trend"},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        context = client.get(
            (
                f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                "/host-image-context?asset_type=cover"
            )
        ).json()
        assert context["schema_version"] == "host_image_generation_context.v0.2"
        assert context["requested_asset_type"] == "cover"
        assert len(context["requests"]) == 1
        request = context["requests"][0]
        assert request["asset_type"] == "cover"
        assert request["aspect_ratio"] == "5:4"
        assert request["expected_cover_candidate_count"] == 0
        assert "no text" in request["prompt"].lower()

        imported = client.post(
            (
                f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                "/cover-candidates/host-import"
            ),
            data={
                "request_id": request["request_id"],
                "expected_plan_revision": str(request["expected_plan_revision"]),
                "expected_cover_candidate_count": str(request["expected_cover_candidate_count"]),
                "host_name": "codex",
                "host_model": "gpt-image-2",
            },
            files={"image_file": ("host-cover.png", _png_bytes(), "image/png")},
        )
        assert imported.status_code == 200, imported.text
        payload = imported.json()
        candidate = payload["candidate"]
        assert candidate["source_type"] == "host_generated"
        assert candidate["provider"] == "host_agent"
        assert candidate["model"] == "gpt-image-2"
        assert (candidate["width"], candidate["height"]) == (1080, 864)
        receipt = candidate["machine_checks"]["host_generation"]
        assert receipt["request_id"] == request["request_id"]
        assert receipt["host_name"] == "codex"
        assert payload["workspace"]["selected_cover"] is None
        workspace_candidate = payload["workspace"]["candidates"][0]
        assert workspace_candidate["selected"] is False
        content = client.get(candidate["content_url"])
        with Image.open(BytesIO(content.content)) as image:
            assert image.size == (1080, 864)

        duplicate = client.post(
            (
                f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}'
                "/cover-candidates/host-import"
            ),
            data={
                "request_id": request["request_id"],
                "expected_plan_revision": str(request["expected_plan_revision"]),
                "expected_cover_candidate_count": "0",
                "host_name": "codex",
                "host_model": "gpt-image-2",
            },
            files={"image_file": ("duplicate.png", _png_bytes(), "image/png")},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "host_cover_revision_changed"


def test_cover_planner_generates_crops_and_selects_controlled_cover(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "cover-planner.db"), image_provider=MockImageProvider())
    with TestClient(app) as client:
        markdown = """# 三步完成志愿核对

先明确目标，再核对证据，最后形成行动清单。

## 行动路径

1. 明确目标院校
2. 核对官方位次
3. 形成志愿梯度
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("cover.md", markdown.encode("utf-8"), "text/markdown")},
            data={"article_type": "tutorial_steps"},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        task = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        selected = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/select',
            json={"plan_id": plan["id"], "expected_task_version": task["version"]},
        ).json()
        task_version = selected["version"]

        workspace = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/cover-candidates'
        ).json()
        assert workspace["cover_brief"]["output_size"] == "1080x864 master / 900x383 headline"
        assert workspace["cover_brief"]["text_policy"] == "image_only"
        generated = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/cover-candidates/generate',
            json={"expected_task_version": task_version},
        )
        assert generated.status_code == 200
        candidate = generated.json()["candidate"]
        assert candidate["source_type"] == "ai_generated"
        assert (candidate["width"], candidate["height"]) == (1080, 864)
        content = client.get(candidate["content_url"])
        with Image.open(BytesIO(content.content)) as image:
            assert image.size == (1080, 864)

        adopted = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/cover-candidates/{candidate["id"]}/select',
            json={"expected_task_version": task_version},
        )
        assert adopted.status_code == 200
        assert adopted.json()["workspace"]["selected_cover"]["width"] == 900
        assert adopted.json()["workspace"]["selected_cover"]["height"] == 383
        assert adopted.json()["workspace"]["candidates"][0]["selected"] is True


def test_cover_fallback_skips_model_and_upload_but_satisfies_delivery_cover(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "cover-fallback.db"), image_provider=ManualImageProvider())
    with TestClient(app) as client:
        markdown = """# 没有图片也能完成封面

先理解趋势，再核对证据，最后形成行动建议。

## 核心判断

教育选择需要兼顾质量、特色与长期办学能力。
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("fallback.md", markdown.encode("utf-8"), "text/markdown")},
            data={"article_type": "viewpoint_trend"},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        task = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        selected = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/select',
            json={"plan_id": plan["id"], "expected_task_version": task["version"]},
        ).json()

        fallback = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/cover-candidates/fallback',
            json={"expected_task_version": selected["version"]},
        )
        assert fallback.status_code == 200
        payload = fallback.json()
        assert payload["candidate"]["source_type"] == "theme_fallback"
        assert payload["candidate"]["provider"] == "deterministic_fallback"
        assert payload["workspace"]["selected_cover"]["output_sha256"] == payload["candidate"]["machine_checks"]["cover_display_output_sha256"]
        assert payload["workspace"]["selected_cover"]["output_sha256"] != payload["candidate"]["output_sha256"]
        assert (payload["workspace"]["selected_cover"]["width"], payload["workspace"]["selected_cover"]["height"]) == (900, 383)
        original_candidate_id = payload["candidate"]["id"]
        original_candidate_sha256 = payload["candidate"]["output_sha256"]
        original_candidate_count = len(payload["workspace"]["candidates"])
        content = client.get(payload["candidate"]["content_url"])
        original_candidate_bytes = content.content
        with Image.open(BytesIO(content.content)) as image:
            assert image.size == (1080, 864)
        detail = client.get(f'/api/v1/article-tasks/{task["id"]}').json()
        cover_finding = next(
            finding
            for finding in detail["input_summary"]["preflight_report"]["findings"]
            if finding["code"] == "missing_cover"
        )
        assert cover_finding["resolved_at"] is not None

        cropped = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/cover-candidates/{payload["candidate"]["id"]}/crop',
            json={
                "expected_task_version": payload["task"]["version"],
                "scale": 1.5,
                "offset_x": 0.2,
                "offset_y": -0.1,
            },
        )
        assert cropped.status_code == 200
        cropped_payload = cropped.json()
        assert cropped_payload["candidate"]["id"] == original_candidate_id
        assert cropped_payload["candidate"]["source_type"] == "theme_fallback"
        assert cropped_payload["candidate"]["output_sha256"] == original_candidate_sha256
        assert client.get(cropped_payload["candidate"]["content_url"]).content == original_candidate_bytes
        assert len(cropped_payload["workspace"]["candidates"]) == original_candidate_count
        assert cropped_payload["workspace"]["selected_cover"]["output_sha256"] == cropped_payload["candidate"]["machine_checks"]["cover_display_output_sha256"]
        assert cropped_payload["workspace"]["selected_cover"]["output_sha256"] != cropped_payload["candidate"]["output_sha256"]
        assert (cropped_payload["workspace"]["selected_cover"]["width"], cropped_payload["workspace"]["selected_cover"]["height"]) == (900, 383)
        selected_content = client.get(cropped_payload["workspace"]["selected_cover"]["content_url"])
        with Image.open(BytesIO(selected_content.content)) as image:
            assert image.size == (900, 383)
        assert cropped_payload["candidate"]["machine_checks"]["presentation_adjustment"] == "operator_cover_display_area"
        assert cropped_payload["candidate"]["machine_checks"]["cover_display_aspect_ratio"] == "2.35:1"
        assert cropped_payload["candidate"]["machine_checks"]["crop_revision"] == 1
        assert cropped_payload["candidate"]["machine_checks"]["crop_transform"] == {
            "scale": 1.5,
            "offset_x": 0.2,
            "offset_y": -0.1,
        }
        assert cropped_payload["candidate"]["machine_checks"]["text_absence"]["status"] == "passed"


def test_cover_planner_reuses_accepted_body_image_without_mutating_it(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "cover-reuse.db"), image_provider=MockImageProvider())
    with TestClient(app) as client:
        markdown = """# 长文封面复用

## 路线说明

1. 明确目标
2. 核对证据
3. 形成行动
"""
        task = client.post(
            "/api/v1/article-tasks",
            files={"markdown_file": ("reuse.md", markdown.encode("utf-8"), "text/markdown")},
        ).json()["task"]
        submit_fixture(client, f'/api/v1/article-tasks/{task["id"]}', task["version"])
        task = client.get(f'/api/v1/article-tasks/{task["id"]}').json()["task"]
        plan = client.get(f'/api/v1/article-tasks/{task["id"]}/plans').json()["plans"][0]
        selected = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/select',
            json={"plan_id": plan["id"], "expected_task_version": task["version"]},
        ).json()
        slots = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/image-slots'
        ).json()["items"]
        assert slots
        slot = slots[0]
        generated = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/image-slots/{slot["image_slot_id"]}/generate',
            json={"mode": "start", "expected_image_revision": slot["state"]["image_revision"]},
        ).json()["image_slot"]
        body_candidate = generated["candidates"][0]
        original_bytes = client.get(body_candidate["content_url"]).content
        client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/image-slots/{slot["image_slot_id"]}/candidates/{body_candidate["id"]}/accept',
            json={"expected_image_revision": generated["image_revision"], "text_verified": True},
        )
        workspace = client.get(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/cover-candidates'
        ).json()
        source = next(item for item in workspace["reuse_sources"] if item["source_type"] == "accepted_body_image")
        reused = client.post(
            f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/cover-candidates/reuse',
            json={
                "expected_task_version": selected["version"],
                "source_type": source["source_type"],
                "source_id": source["source_id"],
            },
        )
        assert reused.status_code == 200
        assert reused.json()["candidate"]["source_type"] == "accepted_body_image"
        assert reused.json()["candidate"]["model"] == "deterministic_cover_fit_v2"
        assert (
            reused.json()["candidate"]["machine_checks"]["cover_fit"]
            == "1080x864_contain_over_soft_backdrop"
        )
        assert client.get(body_candidate["content_url"]).content == original_bytes


def test_wechat_draft_uses_frozen_revision_and_replays_without_duplicate(tmp_path: Path) -> None:
    publisher = _SuccessfulWechatPublisher()
    app = create_app(str(tmp_path / "wechat-draft.db"), wechat_publisher=publisher)
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task, "freeze-for-wechat")
        revision = frozen["revision"]
        frozen_task = frozen["task"]
        payload = {
            "expected_task_version": frozen_task["version"],
            "draft_slot": revision["suggested_draft_slot"],
        }
        created = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/wechat-draft',
            headers={"Idempotency-Key": "wechat-real-1", "X-Operator-Id": "operator"},
            json=payload,
        )
        assert created.status_code == 200, created.text
        result = created.json()
        assert result["operation"]["provider"] == "wechat_api"
        assert result["operation"]["is_mock"] is False
        assert result["operation"]["status"] == "succeeded"
        assert result["operation"]["media_id"] == "REAL_MEDIA_001"
        assert result["task"]["status"] == "wechat_draft_created"

        replay = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/wechat-draft',
            headers={"Idempotency-Key": "wechat-real-1", "X-Operator-Id": "operator"},
            json=payload,
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotency_replayed"] is True
        assert replay.json()["operation"]["id"] == result["operation"]["id"]
        assert publisher.publish_count == 1

        bundle = client.get(f'/api/v1/publication-revisions/{revision["id"]}/bundle')
        assert bundle.status_code == 200
        assert bundle.headers["content-type"] == "application/zip"


def test_failed_wechat_draft_can_retry_once_without_creating_a_new_operation(tmp_path: Path) -> None:
    publisher = _FailThenSucceedWechatPublisher()
    app = create_app(str(tmp_path / "wechat-draft-retry.db"), wechat_publisher=publisher)
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task, "freeze-for-wechat-retry")
        revision = frozen["revision"]
        failed = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/wechat-draft',
            headers={"Idempotency-Key": "wechat-fail-1", "X-Operator-Id": "operator"},
            json={
                "expected_task_version": frozen["task"]["version"],
                "draft_slot": revision["suggested_draft_slot"],
            },
        )
        assert failed.status_code == 200, failed.text
        failed_result = failed.json()
        assert failed_result["operation"]["status"] == "failed"
        assert failed_result["task"]["status"] == "wechat_draft_failed"

        retried = client.post(
            f'/api/v1/draft-operations/{failed_result["operation"]["id"]}/wechat-retry',
            headers={"Idempotency-Key": "wechat-retry-1", "X-Operator-Id": "operator"},
            json={
                "expected_task_version": failed_result["task"]["version"],
                "expected_operation_version": failed_result["operation"]["version"],
            },
        )
        assert retried.status_code == 200, retried.text
        retry_result = retried.json()
        assert retry_result["idempotency_replayed"] is False
        assert retry_result["operation"]["id"] == failed_result["operation"]["id"]
        assert retry_result["operation"]["status"] == "succeeded"
        assert retry_result["operation"]["media_id"] == "REAL_MEDIA_RETRY_001"
        assert retry_result["task"]["status"] == "wechat_draft_created"
        assert publisher.publish_count == 2

        replay = client.post(
            f'/api/v1/draft-operations/{failed_result["operation"]["id"]}/wechat-retry',
            headers={"Idempotency-Key": "wechat-retry-1", "X-Operator-Id": "operator"},
            json={
                "expected_task_version": failed_result["task"]["version"],
                "expected_operation_version": failed_result["operation"]["version"],
            },
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotency_replayed"] is True
        assert publisher.publish_count == 2


def test_unknown_wechat_draft_can_unlock_after_backend_confirms_absence_and_retry(tmp_path: Path) -> None:
    publisher = _UnknownThenSucceedWechatPublisher()
    app = create_app(str(tmp_path / "wechat-draft-unknown-unlock.db"), wechat_publisher=publisher)
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task, "freeze-for-wechat-unknown-unlock")
        revision = frozen["revision"]
        unknown = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/wechat-draft',
            headers={"Idempotency-Key": "wechat-unknown-unlock", "X-Operator-Id": "operator"},
            json={
                "expected_task_version": frozen["task"]["version"],
                "draft_slot": revision["suggested_draft_slot"],
            },
        ).json()
        assert unknown["operation"]["status"] == "unknown"
        assert unknown["task"]["status"] == "wechat_draft_unknown"
        endpoint = f'/api/v1/article-tasks/{unknown["task"]["id"]}'
        check = client.get(endpoint).json()
        assert check["next_action"] == "verify_wechat_backend"
        assert check["available_actions"] == ["verify_wechat_backend"]
        assert publisher.publish_count == 1

        resolved = client.post(
            f'/api/v1/draft-operations/{unknown["operation"]["id"]}/resolve-unknown',
            headers={"Idempotency-Key": "confirm-wechat-absent", "X-Operator-Id": "operator"},
            json={
                "expected_task_version": unknown["task"]["version"],
                "expected_operation_version": unknown["operation"]["version"],
                "outcome": "confirmed_not_created",
                "evidence": "用户已在微信公众号后台确认没有创建该草稿。",
            },
        )
        assert resolved.status_code == 200, resolved.text
        unlocked = resolved.json()
        assert unlocked["operation"]["status"] == "failed"
        assert unlocked["operation"]["last_error"]["retryable"] is True
        assert unlocked["task"]["status"] == "wechat_draft_failed"
        assert client.get(endpoint).json()["next_action"] == "view_draft_error"

        retried = client.post(
            f'/api/v1/draft-operations/{unknown["operation"]["id"]}/wechat-retry',
            headers={"Idempotency-Key": "retry-after-wechat-reconcile", "X-Operator-Id": "operator"},
            json={
                "expected_task_version": unlocked["task"]["version"],
                "expected_operation_version": unlocked["operation"]["version"],
            },
        )
        assert retried.status_code == 200, retried.text
        assert retried.json()["operation"]["status"] == "succeeded"
        assert retried.json()["operation"]["media_id"] == "REAL_MEDIA_AFTER_RECONCILE"
        assert client.get(endpoint).json()["next_action"] == "view_wechat_draft"
        assert publisher.publish_count == 2


def test_unknown_wechat_draft_can_be_confirmed_succeeded_without_media_id(tmp_path: Path) -> None:
    publisher = _UnknownThenSucceedWechatPublisher()
    app = create_app(str(tmp_path / "wechat-draft-unknown-found.db"), wechat_publisher=publisher)
    with TestClient(app) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task, "freeze-for-wechat-unknown-found")
        revision = frozen["revision"]
        unknown = client.post(
            f'/api/v1/publication-revisions/{revision["id"]}/wechat-draft',
            headers={"Idempotency-Key": "wechat-unknown-found", "X-Operator-Id": "operator"},
            json={
                "expected_task_version": frozen["task"]["version"],
                "draft_slot": revision["suggested_draft_slot"],
            },
        ).json()

        resolved = client.post(
            f'/api/v1/draft-operations/{unknown["operation"]["id"]}/resolve-unknown',
            headers={"Idempotency-Key": "confirm-wechat-found", "X-Operator-Id": "operator"},
            json={
                "expected_task_version": unknown["task"]["version"],
                "expected_operation_version": unknown["operation"]["version"],
                "outcome": "confirmed_succeeded",
                "evidence": "用户已在微信公众号后台确认该草稿已经存在。",
            },
        )
        assert resolved.status_code == 200, resolved.text
        confirmed = resolved.json()
        assert confirmed["operation"]["status"] == "succeeded"
        assert confirmed["operation"]["media_id"] is None
        assert confirmed["task"]["status"] == "wechat_draft_created"

        assert app.state.repository.suggested_draft_slot(task["id"]) == "draft-2"
