"""Changing presentation must not touch the five independently adopted occurrences."""

import pytest
from bs4 import BeautifulSoup

from test_article_images import SOURCE, illustrated  # noqa: F401 - reuse the isolated task fixture
from visual_director.component_catalog import VISUAL_SYSTEM_ORDER


CAPTION = "img 标签示例：木椅修复后的局部 & 工具摆放，以下长编号与原图一致。" + "CHAIR" * 18
CAPTION_FIELDS = '[data-content-role="image-caption"], [data-theme-field="caption"]'


@pytest.mark.parametrize("illustrated", [SOURCE.replace("上午", "  ImG  ").replace("下午", CAPTION)],
                         indirect=True, ids=["placeholder-and-caption"])
def test_switch_every_official_theme_preserves_body_images(illustrated):
    client, artifact, expected, *_ = illustrated
    record = client.app.state.repository.get_artifact_record(artifact)
    url = f'/api/v1/article-tasks/{record["task_id"]}'
    plan_url = f'{url}/plans/{record["plan_id"]}'
    initial = client.get(plan_url).json()["plan"]
    original_slots = initial["image_slots"]
    for theme in VISUAL_SYSTEM_ORDER:
        plan = client.get(plan_url).json()["plan"]
        if plan["visual_system"] != theme:
            switched = client.patch(plan_url + "/theme", json={
                "visual_system": theme, "expected_plan_revision": plan["revision"]
            })
            assert switched.status_code == 200, (theme, switched.text[:300])
            plan = client.get(plan_url).json()["plan"]
        assert plan["visual_system"] == theme
        assert [s["anchor_block_id"] for s in plan["image_slots"]] == [s["anchor_block_id"] for s in original_slots]
        preview = client.get(f'/api/v1/render-artifacts/{plan["preview_artifact_id"]}/content')
        copy = client.get(url + "/clipboard", headers={"X-Local-Intent": "local-operator"},
                          params={"plan_id": plan["id"], "plan_revision": plan["revision"], "content_revision": 0})
        for response in (preview, copy):
            assert response.status_code == 200, (theme, response.text[:300])
        for markup in (preview.text, copy.json()["html"]):
            body = BeautifulSoup(markup, "html.parser").main
            frames = body.select(".source-image-anchor, .image-slot-anchor")
            assert [node["id"] for node in frames] == list(expected), theme
            assert all(node.find("img") for node in frames), theme
            first, second = body.select(".source-image-anchor")
            # Theme decoration (e.g. the static 图 seal) isn't caption text.
            assert not first.select(CAPTION_FIELDS) and "ImG" not in first.get_text(), theme
            assert first.find("img", alt="运营替换的原稿图片"), theme
            caption, = second.select(CAPTION_FIELDS)
            assert caption.get_text(strip=True) == CAPTION, theme
            assert second.find("img", alt=CAPTION), theme
            assert all(not slot.select(CAPTION_FIELDS) for slot in body.select(".image-slot-anchor")), theme
            if theme == "editorial_contrast":
                style = caption["style"]
                assert "font-size:12px;" in style and "overflow-wrap:anywhere;" in style
