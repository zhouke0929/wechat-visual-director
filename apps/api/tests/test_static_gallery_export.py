from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest
from PIL import Image


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "export_theme_gallery.py"
SPEC = importlib.util.spec_from_file_location("export_theme_gallery", SCRIPT)
assert SPEC and SPEC.loader
exporter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(exporter)


def gallery(compression: int, *, color=(26, 37, 48, 255), style="width:20px", status="pass", bad_hash=False):
    output = io.BytesIO()
    Image.new("RGBA", (20, 20), color).save(output, format="PNG", compress_level=compression)
    content = output.getvalue()
    digest = "0" * 64 if bad_hash else hashlib.sha256(content).hexdigest()
    encoded = base64.b64encode(content).decode("ascii")
    html = (f'<img data-theme-decoration="{digest}" data-decoration-compiler="drawing_png.v1" '
            f'src="data:image/png;base64,{encoded}" style="{style}" />')
    return json.dumps({"themes": [{
        "article_preview_html": html,
        "delivery_report": {"rehearsal": {"roles": [{"status": status, "decoration_bytes": len(content)}]}},
    }]})


def test_gallery_allows_different_png_encoding_with_same_pixels():
    stored = gallery(0)
    current = gallery(9)
    assert stored != current
    assert exporter.gallery_contents_match(stored, current)


def test_gallery_detects_layout_pixels_delivery_status_and_bad_hash():
    expected = gallery(0)
    assert not exporter.gallery_contents_match(expected, gallery(9, color=(26, 37, 49, 255)))
    assert not exporter.gallery_contents_match(expected, gallery(9, style="width:18px"))
    assert not exporter.gallery_contents_match(expected, gallery(9, status="blocking"))
    assert not exporter.gallery_contents_match(expected, gallery(9, bad_hash=True))


def sample_themes(compression=0):
    generated = json.loads(gallery(compression))["themes"][0]
    header = f'<header>{generated["article_preview_html"]}标题 &amp; 插画</header>'
    section = '<section data-theme-layout="hero">\n<section><header>副题</header></section></section>'
    return [
        {
            **generated, "id": theme_id, "label": "示例", "english": theme_id.upper(),
            "description": "排版预览", "palette": ["#222222"],
            "article_preview_html": f"<div><aside>贴纸</aside>{hero}<main>正文</main></div>",
        }
        for theme_id, hero in [("first", header), ("second", section)]
    ]


@pytest.fixture
def exported(tmp_path, monkeypatch):
    data = tmp_path / "site" / "data"
    monkeypatch.setattr(exporter, "OUTPUT", data / "themes.json")
    monkeypatch.setattr(exporter, "STICKER_SOURCE", tmp_path / "stickers")
    monkeypatch.setattr(exporter, "STICKER_OUTPUT", tmp_path / "site" / "stickers")
    monkeypatch.setattr(exporter, "build_theme_gallery", sample_themes)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    assert exporter.main() == 0
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--check"])
    return data


def test_showcase_uses_the_first_matching_element_and_exact_article(exported, monkeypatch):
    snapshot = json.loads((exported / "themes.json").read_text(encoding="utf-8"))
    index = json.loads((exported / "theme-index.json").read_text(encoding="utf-8"))
    assert snapshot["themes"] == sample_themes()
    assert index["schema_version"] == snapshot["schema_version"]
    assert [card["id"] for card in index["themes"]] == ["first", "second"]
    for theme, card in zip(snapshot["themes"], index["themes"], strict=True):
        article = theme["article_preview_html"]
        assert card == {
            **{key: theme[key] for key in ("id", "label", "english", "description", "palette")},
            "hero_html": article.split("</aside>")[1].split("<main>")[0],
        }
        preview = exported / "previews" / f"{theme['id']}.json"
        assert json.loads(preview.read_text(encoding="utf-8")) == {
            "id": theme["id"], "article_preview_html": article,
        }
    # The renderer's PNG encoding changed; the three committed views agree.
    monkeypatch.setattr(exporter, "build_theme_gallery", lambda: sample_themes(9))
    assert exporter.main() == 0


@pytest.mark.parametrize(("name", "replacement"), [
    ("theme-index.json", None),
    ("theme-index.json", b"{}"),
    ("previews/second.json", None),
    ("previews/second.json", b"{"),
    ("previews/second.json", b"\xff"),
    ("previews/second.json", b'{"id":"first","article_preview_html":"wrong"}'),
    ("previews/retired.json", b"{}"),
])
def test_check_reports_missing_broken_or_stale_views_without_writing(exported, capsys, name, replacement):
    path = exported / name
    if replacement is None:
        path.unlink()
    else:
        path.write_bytes(replacement)
    assert exporter.main() == 1
    assert f"site/data/{name}" in capsys.readouterr().out
    assert (path.read_bytes() if path.exists() else None) == replacement


def test_reexport_keeps_unrelated_files_and_rejects_incomplete_samples(exported):
    note = exported / "previews" / "README.md"
    note.write_text("keep", encoding="utf-8")
    snapshot = json.loads((exported / "themes.json").read_text(encoding="utf-8"))
    exporter.write_showcase(json.dumps(snapshot))
    assert exporter.main() == 0
    assert note.read_text(encoding="utf-8") == "keep"

    snapshot["themes"][0]["article_preview_html"] += "<p>new</p>"
    snapshot["themes"][1]["article_preview_html"] = "<main>missing hero</main>"
    with pytest.raises(ValueError, match="Missing gallery hero: second"):
        exporter.write_showcase(json.dumps(snapshot))
    assert exporter.main() == 0  # No partial update to the first theme.


@pytest.mark.parametrize("bad_id", ["../outside", r"..\outside", "nul", "first"])
def test_export_rejects_unsafe_or_duplicate_paths_before_writing(tmp_path, monkeypatch, bad_id):
    monkeypatch.setattr(exporter, "OUTPUT", tmp_path / "site" / "data" / "themes.json")
    themes = sample_themes()
    themes[1]["id"] = bad_id
    with pytest.raises(ValueError, match="gallery theme ID"):
        exporter.write_showcase(json.dumps({"schema_version": "test", "themes": themes}))
    assert not list(tmp_path.iterdir())
