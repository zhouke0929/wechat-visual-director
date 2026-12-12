"""Changing presentation must not touch the five independently adopted occurrences."""

from test_article_images import illustrated  # noqa: F401 - reuse the isolated task fixture
from visual_director.component_catalog import VISUAL_SYSTEM_ORDER
from bs4 import BeautifulSoup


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
