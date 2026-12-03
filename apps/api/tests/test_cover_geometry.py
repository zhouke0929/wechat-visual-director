"""Cover framing and transports, exercised without a real task, model or API key."""
import base64
import json
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from test_cover_concept_prompt import _import, _prepare
from test_image_provider import FakeResponse
from visual_director.component_catalog import VISUAL_SYSTEM_ORDER
from visual_director.cover_generation import build_host_cover_request
from visual_director.cover_geometry import (
    COVER_FRAMING_EN, COVER_FRAMING_ZH, COVER_MASTER_RATIO, SAFE_HEIGHT_PERCENT,
    WECHAT_COVER_MASTER_SIZE, WECHAT_HEADLINE_COVER_SIZE,
)
from visual_director.image_provider import (
    GeminiImageProvider, ImagesApiProvider, MockImageProvider, build_cover_prompt, generate_cover_image,
)
from visual_director.main import _crop_cover, _fit_cover, create_app
from visual_director.visual_dna import resolve_article_image_direction


@pytest.mark.parametrize("profile,framing", [("generic", COVER_FRAMING_EN), ("seedream", COVER_FRAMING_ZH)])
def test_whole_catalog_uses_same_safe_window_and_keeps_full_scene(profile, framing):
    for theme in VISUAL_SYSTEM_ORDER:
        for article_type in ("data_policy", "tutorial_steps", "viewpoint_trend", "lively_growth"):
            direction = resolve_article_image_direction(visual_system=theme, article_type=article_type, provider_profile=profile)
            scene = ("掀起一角纸页，底下的木纹显露。" * 12)[:120]
            brief = {"article_type": article_type, "scene_anchor": scene, "narrative": scene, "image_art_direction": direction}
            for explicit in (False, True):
                prompt = build_cover_prompt(brief | ({"cover_concept_sha256": "signed"} if explicit else {}),
                                            prompt_profile=profile)
                assert len(prompt) <= 1000 and framing in prompt, (theme, article_type, explicit)
                assert not explicit or scene in prompt


def test_safe_window_is_inside_the_actual_default_headline_crop():
    width, height = WECHAT_COVER_MASTER_SIZE
    out_w, out_h = WECHAT_HEADLINE_COVER_SIZE
    assert SAFE_HEIGHT_PERCENT / 100 < width * out_h / out_w / height < .54
    master = Image.new("RGB", (width, height), "white")
    safe_half = height * SAFE_HEIGHT_PERCENT / 200
    ImageDraw.Draw(master).rectangle((60, round(height / 2 - safe_half), width - 60, round(height / 2 + safe_half)), fill="red")
    src = BytesIO()
    master.save(src, "PNG")
    with Image.open(BytesIO(_crop_cover(src.getvalue(), scale=1, offset_x=0, offset_y=0))) as headline:
        assert headline.size == WECHAT_HEADLINE_COVER_SIZE
        mid = headline.width // 2
        assert [headline.getpixel((mid, y)) for y in (3, 40, out_h - 41, out_h - 4)] == [
            (255, 255, 255), (255, 0, 0), (255, 0, 0), (255, 255, 255),
        ]


@pytest.mark.parametrize("protocol,host,model,setting,expected", [
    ("openai", "api.openai.com", "gpt-image-2", "1K", "1280x1024"),
    ("openai", "api.openai.com", "gpt-image-1", "2K", "1536x1024"),
    ("openai", "relay.example.com", "gpt-image-2", "1K", "1536x1024"),
    ("ark", "ark.cn-beijing.volces.com", "doubao-seedream-5.0-lite", "2K", "2K"),
    ("ark_plan", "ark.cn-beijing.volces.com", "ep-custom", "1K", "1K"),
    ("dashscope", "dashscope.aliyuncs.com", "qwen-image-2.0", "2K", "1600*1280"),
    ("dashscope", "dashscope.aliyuncs.com", "wan2.6-t2i", "1K", "1280*1024"),
    ("dashscope", "dashscope.aliyuncs.com", "qwen-image-plus", "1K", "1328*992"),
    ("dashscope", "relay.example.com", "qwen-image-2.0", "1K", "1328*992"),
    ("extended", "apihub.agnes-ai.com", "agnes-image-2.1-flash", "1K", "1K"),
])
def test_cover_wire_size_respects_adapter_and_resolution(protocol, host, model, setting, expected):
    provider = ImagesApiProvider(api_key="test", endpoint=f"https://{host}/images/generations",
                                 model=model, protocol=protocol, size=setting)
    payload = provider._payload(prompt="scene", aspect_ratio=COVER_MASTER_RATIO)
    assert payload.get("parameters", payload)["size"] == expected
    assert payload.get("ratio") == ("4:3" if protocol == "extended" else None)


@pytest.mark.parametrize("provider", [ImagesApiProvider, GeminiImageProvider])
def test_cover_preserves_edges_of_wider_model_output_until_shared_master_fit(provider):
    source = Image.new("RGB", (768, 512), "white")
    draw = ImageDraw.Draw(source)
    draw.rectangle((0, 0, 30, 511), fill="red")
    draw.rectangle((737, 0, 767, 511), fill="blue")
    raw = BytesIO()
    source.save(raw, "PNG")
    encoded = base64.b64encode(raw.getvalue()).decode()
    response = {"output_image": {"data": encoded}} if provider is GeminiImageProvider else {"data": [{"b64_json": encoded}]}
    adapter = provider(api_key="test", urlopen=lambda *a, **kw: FakeResponse(json.dumps(response).encode(), "application/json"))
    output = generate_cover_image(adapter, prompt="scene", candidate_index=1)
    assert output.content == raw.getvalue()  # no provider-side center crop or re-encoding
    with Image.open(BytesIO(_crop_cover(_fit_cover(output.content), scale=1, offset_x=0, offset_y=0))) as headline:
        assert headline.size == WECHAT_HEADLINE_COVER_SIZE
        assert headline.getpixel((5, 191)) == (255, 0, 0)
        assert headline.getpixel((894, 191)) == (0, 0, 255)


def test_gemini_and_custom_transports_do_not_force_unsupported_wire_ratios():
    known = GeminiImageProvider(api_key="test")
    relay = GeminiImageProvider(api_key="test", endpoint="https://relay.example.com/v1beta/interactions")
    unknown = GeminiImageProvider(api_key="test", model="unknown")
    assert [p._payload(prompt="scene", aspect_ratio=COVER_MASTER_RATIO)["response_format"]["aspect_ratio"]
            for p in (known, relay, unknown)] == [COVER_MASTER_RATIO, "4:3", "4:3"]

    class LegacyProvider:
        def generate(self, *, aspect_ratio, **kwargs):
            assert aspect_ratio == "4:3"
            return MockImageProvider().generate(aspect_ratio=aspect_ratio, **kwargs)

    assert generate_cover_image(LegacyProvider(), prompt="scene", candidate_index=1).width == 1152


def test_old_cover_request_imports_original_prompt_and_workbench_uses_new_geometry(tmp_path, monkeypatch):
    mock = MockImageProvider()
    generated = mock.generate
    def record(**kwargs):
        assert kwargs["aspect_ratio"] == COVER_MASTER_RATIO and COVER_FRAMING_EN in kwargs["prompt"]
        return generated(**kwargs)
    monkeypatch.setattr(mock, "generate", record)
    with TestClient(create_app(str(tmp_path / "independent.db"), image_provider=mock)) as client:
        task, plan, revision = _prepare(client)
        brief = client.get(plan + "/cover-candidates").json()["cover_brief"]
        old = build_host_cover_request(task.split("/")[-1], plan.split("/")[-1], revision, brief, 0, legacy_framing=True)
        fresh, = client.get(plan + "/host-image-context", params={"asset_type": "cover"}).json()["requests"]
        assert old["request_id"] != fresh["request_id"] and fresh["aspect_ratio"] == COVER_MASTER_RATIO
        assert _import(client, plan, {**old, "request_id": "invalid-id"}).status_code == 409
        imported = _import(client, plan, old)
        assert imported.status_code == 200, imported.text
        stored = imported.json()["candidate"]
        assert stored["provider_prompt"] == old["prompt"]
        assert stored["machine_checks"]["host_generation"]["prompt_sha256"] == old["prompt_sha256"]
        assert _import(client, plan, old).status_code == 409
        response = client.post(plan + "/cover-candidates/generate", json={
            "expected_task_version": client.get(task).json()["task"]["version"],
        })
        assert response.status_code == 200, response.text
        candidate = response.json()["candidate"]
        assert (candidate["width"], candidate["height"]) == WECHAT_COVER_MASTER_SIZE
