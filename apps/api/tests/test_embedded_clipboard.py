"""Embedded copy is local, complete, bounded and byte-preserving."""
import base64
import copy
import hashlib
import io
import json
import re
import random
import zipfile

import pytest
from PIL import Image
from fastapi.testclient import TestClient

from test_delivery import _assets, _revision
from test_api_workflow import _prepare_publication_ready_task, _freeze_publication
from test_article_images import SOURCE, _png, illustrated  # noqa: F401 - isolated article with both original and planned images
from visual_director import delivery
from visual_director.delivery import build_clipboard_payload, ClipboardPreparationError
from visual_director.main import create_app


def fixture(tmp_path, format="PNG"):
    assets, paths = _assets(tmp_path)
    image = Image.new("RGBA" if format == "PNG" else "RGB", (120, 60), (90, 140, 100, 0) if format == "PNG" else (90, 140, 100))
    image.save(paths['body-id'][0], format=format)
    data = paths['body-id'][0].read_bytes()
    assets[1]['output_sha256'] = hashlib.sha256(data).hexdigest()
    return assets, paths, data


def motion_bytes(fmt, colors):
    frames = [Image.new("RGB", (480, 360), color) for color in colors]
    buf = io.BytesIO()
    frames[0].save(buf, fmt, save_all=True, append_images=frames[1:], duration=[90, 1330], loop=0)
    return buf.getvalue()


def test_embedded_motion_warning_is_specific_to_animated_webp(tmp_path):
    assets, paths, _ = fixture(tmp_path, "WEBP")
    def prepare():
        return build_clipboard_payload(_revision(), assets, lambda _: "", read_asset=paths.__getitem__)

    assert "motion_warning" not in prepare()
    data = motion_bytes("WEBP", ["blue", "red"])
    paths["body-id"][0].write_bytes(data)
    assets[1]["output_sha256"] = hashlib.sha256(data).hexdigest()
    result = prepare()
    assert "正文图片 1 是动画 WebP" in result["motion_warning"]
    assert result["motion_warning"] == result["warnings"][0]
    assert result["motion_warning"] not in result["html"]
    assert base64.b64encode(data).decode() in result["html"]


def test_motion_warning_counts_rendered_originals_not_files_or_database_order(tmp_path):
    assets, paths, _ = fixture(tmp_path)
    data = motion_bytes("WEBP", ["red", "yellow"])
    assets[1]["asset_role"] = "source_body_image"
    assets += [
        {**assets[1], "asset_token": "decoration", "id": "sticker", "asset_role": "theme_decoration"},
        {**assets[1], "asset_token": "animation", "id": "motion", "output_sha256": hashlib.sha256(data).hexdigest()},
        {**assets[1], "asset_token": "unused", "id": "missing"},
    ]
    paths["sticker"] = paths["body-id"]
    paths["motion"] = (data, "image/webp")
    revision = _revision()
    revision["frozen_html"] = (
        '<main><img src="asset://decoration"><img src="asset://animation">'
        '<img src="asset://body-one"><img src="asset://animation"></main>'
    )
    result = build_clipboard_payload(revision, assets, lambda _: "", read_asset=paths.__getitem__)
    assert "原图 1、3 是动画 WebP" in result["motion_warning"]
    assert result["html"].count("data:image/webp") == 2


def test_motion_locations_match_review_in_working_copy_freeze_and_both_uploads(illustrated, tmp_path):
    from test_wechat_upload_recovery import publisher

    client, artifact, _, decide, working_copy, freeze = illustrated
    record = client.app.state.repository.get_artifact_record(artifact)
    url = f'/api/v1/article-tasks/{record["task_id"]}'
    plan_url = f'{url}/plans/{record["plan_id"]}'
    data = motion_bytes("WEBP", ["blue", "red"])
    files = {"image_file": ("private-file.webp", data, "image/webp")}
    for block_id in ("block-006", "block-003"):
        upload = client.post(url + "/preflight/findings/source_image_requires_import/replace-asset",
                             data={"block_id": block_id, "expected_task_version": client.get(url).json()["task"]["version"]},
                             files=files)
        assert upload.status_code == 200, upload.text
    decide(0, None)
    second = client.get(plan_url + "/image-slots").json()["items"][1]
    replaced = client.post(f'{plan_url}/image-slots/{second["image_slot_id"]}/replace',
                           data={"expected_image_revision": second["state"]["image_revision"]}, files=files)
    assert replaced.status_code == 200, replaced.text
    working = working_copy()
    frozen = freeze().json()
    revision = frozen["revision"]
    final = "/api/v1/publication-revisions/" + revision["id"]
    locations = "原图 1、2、配图 02 是动画 WebP"
    for response in (working, client.get(final + "/clipboard")):
        assert response.status_code == 200, response.text
        payload = response.json()
        assert locations in payload["motion_warning"]
        assert payload["html"].count("data:image/webp") == 3
        assert "visual_plan" not in payload and "private-file" not in payload["motion_warning"]
        assert "动画 WebP" not in payload["text"] + payload["html"]

    client.app.state.wechat_publisher = publisher(tmp_path, lambda *a, **kw: pytest.fail("No token or uploads"))
    hosted = client.post(final + "/clipboard/wechat", headers={"X-Local-Intent": "local-operator"})
    assert hosted.status_code == 409, hosted.text
    draft = client.post(final + "/wechat-draft", headers={"Idempotency-Key": "webp"},
                        json={"expected_task_version": frozen["task"]["version"], "draft_slot": revision["suggested_draft_slot"]})
    assert draft.status_code == 200, draft.text
    operation = draft.json()["operation"]
    assert operation["status"] == "failed"
    for error in (hosted.json()["error"], operation["last_error"]):
        assert error["code"] == "animated_webp_requires_gif"
        assert locations in error["message"] and "原始 GIF" in error["message"]
        assert "Agent" in error["message"] and "配图审核" in error["message"]
        assert "private-file" not in error["message"]


def test_original_and_replacement_gifs_survive_switch_freeze_copy_and_bundle(illustrated):
    client, artifact, _, _, _, freeze = illustrated
    item = client.app.state.repository.get_artifact_record(artifact)
    url = f'/api/v1/article-tasks/{item["task_id"]}'
    plan_url = f'{url}/plans/{item["plan_id"]}'
    original = motion_bytes("GIF", ["red", "green"])
    replacement = motion_bytes("GIF", ["orange", "blue"])
    upload = client.post(url + "/preflight/findings/source_image_requires_import/replace-asset",
                         data={"block_id": "block-003", "expected_task_version": client.get(url).json()["task"]["version"]},
                         files={"image_file": ("first.gif", original, "image/gif")})
    assert upload.status_code == 200, upload.text
    slot = client.get(plan_url + "/image-slots").json()["items"][0]
    replace = client.post(f'{plan_url}/image-slots/{slot["image_slot_id"]}/replace',
                          data={"expected_image_revision": slot["state"]["image_revision"]},
                          files={"image_file": ("second.gif", replacement, "image/gif")})
    assert replace.status_code == 200, replace.text
    revision = client.get(plan_url).json()["plan"]["revision"]
    changed = client.patch(plan_url + "/theme", json={"visual_system": "retro_window", "expected_plan_revision": revision})
    assert changed.status_code == 200, changed.text
    plan = client.get(plan_url).json()["plan"]
    working = client.get(url + "/clipboard", headers={"X-Local-Intent": "local-operator"},
                         params={"plan_id": plan["id"], "plan_revision": plan["revision"], "content_revision": 0})
    frozen = freeze()
    assert frozen.status_code == 201, frozen.text
    confirmed = frozen.json()["revision"]
    assert confirmed["asset_summary"]["body_gif_count"] == 2
    assert "video_posters" not in confirmed and "video_posters" not in client.get(url).json()
    final = "/api/v1/publication-revisions/" + confirmed["id"]
    for response in (working, client.get(final + "/clipboard")):
        assert response.status_code == 200
        payload = response.json()
        assert "motion_warning" not in payload
        assert "video_poster_count" not in payload
        uris = re.findall(r'src="data:image/gif;base64,([^"]+)"', payload["html"])
        assert [base64.b64decode(data) for data in uris] == [replacement, original]
        assert "上午" in payload["html"]
    with zipfile.ZipFile(io.BytesIO(client.get(final + "/bundle").content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        gifs = [a for a in manifest["assets"] if a["content_type"] == "image/gif"]
        assert len(gifs) == 2
        for asset in gifs:
            name = asset["relative_filename"]
            assert name.endswith(".gif") and name.encode() in archive.read("article.html")
            expected = {"planned_image": replacement, "source_body_image": original}[asset["asset_role"]]
            assert archive.read("assets/" + name) == expected
    repo = client.app.state.repository
    frozen_gif = next(a for a in repo.list_publication_assets(confirmed["id"]) if a["asset_role"] == "source_body_image")
    path, _ = repo.get_publication_asset(frozen_gif["id"])
    path.write_bytes(replacement)
    for endpoint in ("/bundle", "/clipboard"):
        response = client.get(final + endpoint)
        assert response.status_code == 409
        assert "application/json" in response.headers["content-type"]


def test_only_explicit_video_positions_are_marked_before_and_after_manual_import(tmp_path):
    source = "# 一日两景\n\n![普通照片](chair.png)\n\n[![](chair.png)](私人目录/晚景.mp4)"
    with TestClient(create_app(str(tmp_path / "poster.db"))) as client:
        created = client.post("/api/v1/article-tasks", files={"markdown_file": ("a.md", source.encode(), "text/markdown")})
        task = created.json()["task"]
        url = f'/api/v1/article-tasks/{task["id"]}'
        context = client.get(url + "/editorial-brief/context")
        first, second = context.json()["context"]["source_images"]
        assert "video_poster" not in first and second["video_poster"] is True
        assert "私人目录" not in context.text
        detail = client.get(url).json()
        assert detail["video_posters"] == [
            {"block_id": "block-003", "source_index": 2, "caption": "", "content_url": None}
        ]
        endpoint = url + "/preflight/findings/source_image_requires_import/replace-asset"
        data = {"block_id": "block-003", "expected_task_version": detail["task"]["version"]}
        uploaded = client.post(endpoint, data=data, files=_png("orange")).json()
        poster, = uploaded["video_posters"]
        assert poster["content_url"].startswith("/api/v1/preflight-assets/")
        assert client.get(poster["content_url"]).content == _png("orange")["image_file"][1]
        stale = client.post(endpoint, data=data, files=_png("green"))
        assert stale.status_code == 409
        assert client.get(url).json()["video_posters"] == [poster]


@pytest.mark.parametrize("illustrated", [
    SOURCE.replace("![上午](chair.png)", "[![上午](chair.png)](私人目录/早.mp4)")
          .replace("![下午](chair.png)", "[![下午](chair.png)](私人目录/晚.mp4)")
], indirect=True)
def test_poster_handoff_follows_occurrences_not_file_or_live_task(illustrated, tmp_path):
    from test_wechat_clipboard import make_publisher

    client, artifact, _, _, working_copy, freeze = illustrated
    record = client.app.state.repository.get_artifact_record(artifact)
    url = f'/api/v1/article-tasks/{record["task_id"]}'
    posters = client.get(url).json()["video_posters"]
    assert [(p["block_id"], p["caption"]) for p in posters] == [("block-003", "上午"), ("block-006", "下午")]
    local = working_copy()
    result = freeze().json()
    revision = result["revision"]
    final = "/api/v1/publication-revisions/" + revision["id"]
    frozen = revision["video_posters"]
    assert [p["caption"] for p in frozen] == ["上午", "下午"]
    assert [p["source_index"] for p in frozen] == [p["source_index"] for p in posters] == [1, 2]
    assert len({p["content_url"] for p in frozen}) == 2
    assert all(p["content_url"].startswith("/api/v1/publication-assets/") for p in frozen)
    assert client.get(url + "/publication-revisions").json()["items"][0]["video_posters"] == frozen
    calls = []
    client.app.state.wechat_publisher = make_publisher(tmp_path, calls)
    hosted = client.post(final + "/clipboard/wechat", headers={"X-Local-Intent": "local-operator"})
    assert calls and set(calls) == {"body-upload"}
    excluded = ("私人目录", ".mp4", "video_poster", "手动替换")
    for response in (local, client.get(final + "/clipboard"), hosted):
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["video_poster_count"] == 2
        assert payload["html"].index("上午") < payload["html"].index("下午")
        assert not any(item in payload["text"] + payload["html"] for item in excluded)
    with zipfile.ZipFile(io.BytesIO(client.get(final + "/bundle").content)) as bundle:
        for name in ("article.md", "article.html", "manifest.json"):
            assert not any(item in bundle.read(name).decode() for item in excluded)
    resumed = client.post(final + "/continue-editing", json={"expected_task_version": result["task"]["version"]})
    updated = client.post(url + "/preflight/findings/source_image_requires_import/replace-asset",
                          data={"block_id": "block-003", "expected_task_version": resumed.json()["task"]["version"]},
                          files=_png("green"))
    changed = updated.json()["video_posters"][0]
    assert changed["content_url"] != posters[0]["content_url"]
    assert client.get(final).json()["video_posters"] == frozen
    assert client.get(frozen[0]["content_url"]).content != client.get(changed["content_url"]).content


@pytest.mark.parametrize('format,mime', [('PNG','image/png'), ('JPEG','image/jpeg'), ('WEBP','image/webp'), ('GIF','image/gif')])
@pytest.mark.parametrize('role', ['theme_decoration', 'planned_image', 'source_image'])
def test_embeds_referenced_images_only_and_preserves_original_bytes(tmp_path, format, mime, role):
    assets, paths, data = fixture(tmp_path, format)
    assets[1]['asset_role'] = role
    revision = _revision()
    revision['frozen_html'] = revision['frozen_html'].replace('</main>', '<p>段落 B</p><img src="asset://body-one" /><p>段落 C</p></main>')
    before = copy.deepcopy(revision)
    reads = []
    def read(id):
        reads.append(id)
        return paths[id]
    payload = build_clipboard_payload(revision, assets, lambda id: 'http://127.0.0.1/'+id, read_asset=read)
    assert reads == ['body-id']  # Neither unused cover nor repeated occurrence is read again.
    assert payload['image_transport'] == 'embedded_data' and payload['image_count'] == 2
    assert payload['html_bytes'] == len(payload['html'].encode('utf-8'))
    sources = re.findall(r'<img src="([^"]+)"', payload['html'])
    assert len(sources) == 2 and sources[0] == sources[1]
    assert sources[0].startswith(f'data:{mime};base64,')
    copied = base64.b64decode(sources[0].split(',',1)[1])
    if format == 'PNG' and role == 'theme_decoration':
        assert len(copied) > 1024
        assert Image.open(io.BytesIO(copied)).convert('RGBA').tobytes() == Image.open(io.BytesIO(data)).convert('RGBA').tobytes()
    else:
        assert copied == data
    if format == 'PNG':
        assert Image.open(io.BytesIO(data)).getpixel((0,0))[3] == 0
    assert '段落 B' in payload['text'] and '段落 C' in payload['text']
    assert '127.0.0.1' not in payload['html'] and 'asset://' not in payload['html']
    assert revision == before


def test_clipboard_fixed_label_tilt_does_not_modify_frozen_or_nonlabels(tmp_path):
    revision = _revision()
    revision['frozen_html'] = revision['frozen_html'].replace('</main>', '<p data-theme-static="true" style="width:52px;transform:rotate(-6deg);border:3px double #123;">01</p><p style="width:52px;transform:rotate(-6deg);">正文</p></main>')
    before = copy.deepcopy(revision)
    assets, _, _ = fixture(tmp_path)
    result = build_clipboard_payload(revision, assets, lambda id:id)
    assert 'width:52px;border:3px double #123;' in result['html']
    assert '<p style="width:52px;transform:rotate(-6deg);">正文</p>' in result['html']
    assert revision == before


@pytest.mark.parametrize('failure,code', [('missing','clipboard_image_unavailable'), ('changed','clipboard_image_changed'), ('corrupt','clipboard_image_invalid'), ('unresolved','clipboard_image_unresolved'), ('file_limit','clipboard_too_large'), ('html_limit','clipboard_too_large'), ('count_limit','clipboard_too_large')])
def test_failure_never_returns_partial_payload(tmp_path, monkeypatch, failure, code):
    assets, paths, data = fixture(tmp_path)
    revision = _revision()
    if failure == 'missing': paths['body-id'][0].unlink()
    if failure == 'changed': paths['body-id'][0].write_bytes(b'changed')
    if failure == 'corrupt':
        paths['body-id'][0].write_bytes(b'not-a-png')
        assets[1]['output_sha256'] = hashlib.sha256(b'not-a-png').hexdigest()
    if failure == 'unresolved': revision['frozen_html'] = revision['frozen_html'].replace('asset://body-one','http://127.0.0.1/missing')
    if failure == 'file_limit': monkeypatch.setattr(delivery, 'CLIPBOARD_IMAGE_MAX_BYTES', len(data)-1)
    if failure == 'html_limit': monkeypatch.setattr(delivery, 'CLIPBOARD_HTML_MAX_BYTES', 200)
    if failure == 'count_limit': monkeypatch.setattr(delivery, 'CLIPBOARD_MAX_IMAGES', 0)
    with pytest.raises(ClipboardPreparationError) as caught:
        build_clipboard_payload(revision, assets, lambda id: 'http://localhost/'+id, read_asset=lambda id: paths[id])
    assert caught.value.code == code
    assert str(tmp_path) not in str(caught.value)


def test_repeated_images_count_toward_expanded_html_budget(tmp_path, monkeypatch):
    assets, paths, _ = fixture(tmp_path)
    revision = _revision()
    one = build_clipboard_payload(revision, assets, lambda id: id, read_asset=lambda id: paths[id])
    monkeypatch.setattr(delivery, 'CLIPBOARD_HTML_MAX_BYTES', one['html_bytes'] + 50)
    revision['frozen_html'] = revision['frozen_html'].replace('</main>', '<img src="asset://body-one" /></main>')
    with pytest.raises(ClipboardPreparationError, match='24 MiB'):
        build_clipboard_payload(revision, assets, lambda id: id, read_asset=lambda id: paths[id])


def test_text_only_does_not_read_assets(tmp_path):
    assets, _, _ = fixture(tmp_path)
    revision = _revision()
    revision['frozen_html'] = revision['frozen_html'].replace('<img src="asset://body-one" />','')
    def unexpected(id): raise AssertionError('No image should be read')
    result = build_clipboard_payload(revision, assets, lambda id: id, read_asset=unexpected)
    assert result['image_transport'] == 'no_images'


def test_multiple_large_photos_and_transparent_decoration(tmp_path):
    assets, paths, decoration = fixture(tmp_path)
    revision = _revision()
    rng = random.Random(19)
    expected = [decoration]
    for index in range(3):
        path = tmp_path / f'photo-{index}.jpg'
        Image.frombytes('RGB', (1600, 1000), rng.randbytes(1600 * 1000 * 3)).save(path, quality=92)
        data = path.read_bytes()
        expected.append(data)
        asset_id = f'photo-{index}'
        assets.append({'id':asset_id, 'asset_token':asset_id, 'asset_role':'planned_image', 'output_sha256':hashlib.sha256(data).hexdigest()})
        paths[asset_id] = (path, 'image/jpeg')
        revision['frozen_html'] = revision['frozen_html'].replace('</main>', f'<p>配图 {index}</p><img src="asset://{asset_id}" /></main>')
    payload = build_clipboard_payload(revision, assets, lambda id:id, read_asset=lambda id:paths[id])
    assert payload['image_count'] == 4
    assert 5 * 1024 * 1024 < payload['html_bytes'] < delivery.CLIPBOARD_HTML_MAX_BYTES
    actual = [base64.b64decode(src.split(',',1)[1]) for src in re.findall(r'<img src="([^"]+)"',payload['html'])]
    assert actual == expected


def test_local_endpoint_never_uses_publisher_and_returns_safe_errors(tmp_path, monkeypatch):
    with TestClient(create_app(str(tmp_path/'workflow.db'))) as client:
        task, plan = _prepare_publication_ready_task(client)
        switched = client.patch(f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/theme', json={'visual_system':'oriental_archive', 'expected_plan_revision':plan['revision']})
        assert switched.status_code == 200
        task = client.get(f'/api/v1/article-tasks/{task["id"]}').json()['task']
        frozen = _freeze_publication(client, task)
        revision_id = frozen['revision']['id']
        repo = client.app.state.repository
        def unexpected(*args, **kwargs): raise AssertionError('No WeChat access allowed')
        monkeypatch.setattr(client.app.state.wechat_publisher, 'prepare_clipboard_images', unexpected)
        monkeypatch.setattr(client.app.state.wechat_publisher, '_credentials', unexpected)
        url = f'/api/v1/publication-revisions/{revision_id}/clipboard'
        before = copy.deepcopy(repo.get_publication_revision(revision_id))
        response = client.get(url)
        assert response.status_code == 200, response.text
        assert response.headers['cache-control'] == 'private, no-store'
        assert response.json()['image_transport'] == 'embedded_data'
        monkeypatch.setattr(delivery, 'CLIPBOARD_HTML_MAX_BYTES', 1)
        error = client.get(url)
        assert error.status_code == 409 and error.json()['error']['code'] == 'clipboard_too_large'
        assert 'html' not in error.json()
        assert repo.get_publication_revision(revision_id) == before
        assert not repo.list_draft_operations(task['id'])
