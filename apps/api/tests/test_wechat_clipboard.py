"""Both delivery paths share image references; no real WeChat requests in tests."""
import copy
import hashlib
import json
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from test_delivery import _assets, _revision, _Response
from test_api_workflow import _prepare_publication_ready_task, _freeze_publication
from visual_director.delivery import build_clipboard_payload
from visual_director.main import create_app
from visual_director.repository import Repository
from visual_director.wechat_publisher import WechatDraftPublisher


def make_publisher(tmp_path, calls, *, cache=None, account='test-account', fail=False):
    def request(req, **kwargs):
        if '/media/uploadimg?' in req.full_url:
            calls.append('body-upload')
            if fail:
                return _Response({'errcode':40164, 'errmsg':'invalid ip'})
            return _Response({'url':f'https://mmbiz.qpic.cn/clipboard-{len(calls)}'})
        if '/material/add_material?' in req.full_url:
            calls.append('material-upload')
            return _Response({'url':f'https://mmbiz.qpic.cn/material-{len(calls)}', 'media_id':f'material-{len(calls)}'})
        if '/draft/add?' in req.full_url:
            calls.append('draft-create')
            return _Response({'media_id':'test-draft'})
        raise AssertionError('Unexpected network operation')
    p = WechatDraftPublisher(tmp_path, requester=request,
        image_cache_get=cache.get_wechat_image_upload if cache else None,
        image_cache_set=cache.save_wechat_image_upload if cache else None)
    p._credentials = lambda: (account, 'test-only-secret', 'test')
    p._access_token = lambda **kwargs: 'test-only-token'
    return p


@pytest.mark.parametrize('role', ['theme_decoration', 'planned_image', 'source_image'])
def test_copy_uploads_all_image_roles_without_cover_or_draft(tmp_path, role):
    assets, paths = _assets(tmp_path)
    assets[1]['asset_role'] = role
    # The same picture occurs twice and has two asset records; upload once by bytes.
    duplicate = {**assets[1], 'id':'duplicate', 'asset_token':'duplicate-token'}
    assets.append(duplicate)
    paths['duplicate'] = paths['body-id']
    revision = _revision()
    revision['frozen_html'] = revision['frozen_html'].replace('</main>', '<img src="asset://duplicate-token" /></main>')
    original = copy.deepcopy(revision)
    calls = []
    publisher = make_publisher(tmp_path, calls)
    prepared = publisher.prepare_clipboard_images(revision, assets, lambda id: paths[id])
    assert calls == ['body-upload']
    assert prepared['asset_urls']['body-id'] == prepared['asset_urls']['duplicate']
    payload = build_clipboard_payload(revision, assets, lambda id: 'http://127.0.0.1/'+id, hosted_asset_urls=prepared['asset_urls'])
    assert payload['image_transport'] == 'wechat_hosted'
    assert payload['image_count'] == 2
    assert '127.0.0.1' not in payload['html'] and 'asset://' not in payload['html']
    assert revision == original


def test_cache_is_scoped_by_upload_endpoint_and_account_across_restart(tmp_path):
    assets, paths = _assets(tmp_path)
    repo = Repository(str(tmp_path/'cache.db'))
    calls = []
    publisher = make_publisher(tmp_path, calls, cache=repo)
    assert publisher.publish(_revision(), assets, lambda id: paths[id]).status == 'succeeded'
    assert calls == ['material-upload', 'material-upload', 'draft-create']
    other = make_publisher(tmp_path, calls, cache=repo)
    assert other.prepare_clipboard_images(_revision(), assets, lambda id: paths[id])['asset_urls']
    assert calls[3:] == ['body-upload']
    again = make_publisher(tmp_path, calls, cache=repo)
    assert again.prepare_clipboard_images(_revision(), assets, paths.__getitem__)['asset_urls']
    assert again.publish(_revision(), assets, paths.__getitem__).status == 'succeeded'
    assert calls[3:] == ['body-upload','draft-create']
    changed = make_publisher(tmp_path, calls, cache=repo, account='another-account')
    changed.prepare_clipboard_images(_revision(), assets, lambda id: paths[id])
    assert calls[-1] == 'body-upload' and len(calls) == 6
    serialized = str(repo.connection.execute('SELECT * FROM wechat_image_upload_cache').fetchall())
    assert 'test-only-secret' not in serialized and 'test-only-token' not in serialized


@pytest.fixture
def animated_gif(tmp_path):
    file = tmp_path / 'original.gif'
    Image.new('RGB', (480, 270), 'red').save(
        file, 'GIF', save_all=True, append_images=[Image.new('RGB', (480, 270), 'blue')],
        duration=[100, 1330], loop=0,
    )
    return file


@pytest.mark.parametrize('order', [('draft', 'copy'), ('copy', 'draft')])
def test_original_gif_uses_same_permanent_url_for_both_transports_and_repeats(tmp_path, animated_gif, order):
    assets, paths = _assets(tmp_path)
    file = animated_gif
    original = file.read_bytes()
    for index in (1, 2):
        key = f'motion-{index}'
        # A stale filename on the first occurrence must not change the MIME or wire filename.
        assets.append({**assets[1], 'id':key, 'asset_token':key, 'asset_role':'source_image',
                       'content_type':'image/gif', 'relative_filename': 'original.png' if index==1 else file.name,
                       'output_sha256':hashlib.sha256(original).hexdigest()})
        paths[key] = (file, 'image/gif')
    assets.append({**assets[1], 'id':'unused', 'asset_token':'unused'})
    revision = _revision()
    revision['frozen_html'] = revision['frozen_html'].replace(
        '</main>', '<img src="asset://motion-1" /><img src="asset://motion-2" /></main>')
    remote_gif = 'https://mmbiz.qpic.cn/gif'
    wires = []
    articles = []
    def request(req, **kwargs):
        url = urlsplit(req.full_url)
        if url.path.endswith('/draft/add'):
            articles.extend(json.loads(req.data)['articles'])
            return _Response({'media_id':'test-draft'})
        if original in req.data:
            assert url.path.endswith('/material/add_material')
            assert parse_qs(url.query)['type'] == ['image']
            assert b'filename="original.gif"' in req.data
            assert b'Content-Type: image/gif' in req.data
            wires.append(req.data.split(b'\r\n\r\n', 1)[1].rsplit(b'\r\n--', 1)[0])
            return _Response({'url':remote_gif,'media_id':'test-animation'})
        if url.path.endswith('/media/uploadimg'):
            return _Response({'url':'https://mmbiz.qpic.cn/clipboard'})
        assert url.path.endswith('/material/add_material')
        return _Response({'url':'https://mmbiz.qpic.cn/permanent','media_id':'test-image'})

    repo = Repository(str(tmp_path / 'cache.db'))
    for action in order:
        p = make_publisher(tmp_path, [], cache=repo)
        p.requester = request
        if action == 'copy':
            urls = p.prepare_clipboard_images(revision, assets, paths.__getitem__)['asset_urls']
            assert urls == {'body-id':'https://mmbiz.qpic.cn/clipboard','motion-1':remote_gif,'motion-2':remote_gif}
        else:
            assert p.publish(revision, assets, paths.__getitem__).status == 'succeeded'
    assert len(articles) == 1
    assert articles[0]['content'].count(remote_gif) == 2
    assert 'https://mmbiz.qpic.cn/permanent' in articles[0]['content']
    assert wires == [original] and file.read_bytes() == original
    with Image.open(BytesIO(wires[0])) as decoded:
        assert decoded.info['loop'] == 0 and decoded.n_frames == 2
        decoded.seek(1)
        assert decoded.info['duration'] == 1330


def test_gif_cover_stops_draft_before_token_but_not_body_only_copy(tmp_path, animated_gif):
    assets, paths = _assets(tmp_path)
    assets[0].update(relative_filename=animated_gif.name, output_sha256=hashlib.sha256(animated_gif.read_bytes()).hexdigest())
    paths['cover-id'] = (animated_gif, 'image/gif')
    calls = []
    p = make_publisher(tmp_path, calls)
    p._access_token = lambda **kwargs: calls.append('token') or 'test-only-token'
    result = p.publish(_revision(), assets[::-1], paths.__getitem__)
    assert result.status == 'failed' and result.error['code'] == 'gif_cover_unsupported'
    assert not calls
    assert p.prepare_clipboard_images(_revision(), assets, paths.__getitem__)['asset_urls']
    assert calls == ['token', 'body-upload']


def test_gif_hosted_copy_retries_token_rejection_but_not_actual_format_rejection(tmp_path, animated_gif):
    assets, paths = _assets(tmp_path)
    original = animated_gif.read_bytes()
    assets[1].update(relative_filename=animated_gif.name, output_sha256=hashlib.sha256(original).hexdigest())
    paths['body-id'] = (animated_gif, 'image/gif')
    calls = []

    def request(req, **kwargs):
        url = urlsplit(req.full_url)
        assert url.path.endswith('/material/add_material') and original in req.data
        calls.extend(parse_qs(url.query)['access_token'])
        return _Response({'errcode':40014 if len(calls) == 1 else 40113})

    p = make_publisher(tmp_path, [])
    p.requester = request
    tokens = iter(('test-original', 'test-replacement'))
    p._access_token = lambda **kwargs: next(tokens)
    error = p.prepare_clipboard_images(_revision(), assets, paths.__getitem__)['error']
    assert calls == ['test-original', 'test-replacement']
    assert error['code'] == 'wechat_image_format_unsupported' and not error['retryable']
    assert error['details'] == {'stage':'upload_image', 'errcode':40113}
    assert not p._image_cache


def test_cover_and_body_with_identical_bytes_keep_separate_receipts(tmp_path):
    assets, paths = _assets(tmp_path)
    assets[0]['output_sha256'] = assets[1]['output_sha256']
    paths['cover-id'] = paths['body-id']
    calls = []
    p = make_publisher(tmp_path, calls)
    for ordered in (assets, assets[::-1]):
        assert p.publish(_revision(), ordered, paths.__getitem__).status == 'succeeded'
    assert calls == ['material-upload','material-upload','draft-create','draft-create']


def test_copy_preparation_failure_keeps_local_fallback_and_no_draft(tmp_path):
    assets, paths = _assets(tmp_path)
    calls = []
    publisher = make_publisher(tmp_path, calls, fail=True)
    prepared = publisher.prepare_clipboard_images(_revision(), assets, lambda id: paths[id])
    assert prepared['error']['code'] == 'wechat_ip_not_whitelisted'
    assert 'asset_urls' not in prepared and calls == ['body-upload']
    local = build_clipboard_payload(_revision(), assets, lambda id: 'http://127.0.0.1/'+id)
    assert local['image_transport'] == 'local_urls'
    assert any('本机图片' in warning for warning in local['warnings'])
    with pytest.raises(ValueError):
        build_clipboard_payload(_revision(), assets, lambda id: 'http://127.0.0.1/'+id, hosted_asset_urls={})


def test_explicit_copy_endpoint_supports_official_decorations_and_never_mutates_drafts(tmp_path):
    calls = []
    publisher = make_publisher(tmp_path, calls)
    with TestClient(create_app(str(tmp_path/'workflow.db'), wechat_publisher=publisher)) as client:
        task, plan = _prepare_publication_ready_task(client)
        switched = client.patch(f'/api/v1/article-tasks/{task["id"]}/plans/{plan["id"]}/theme', json={'visual_system':'oriental_archive', 'expected_plan_revision':plan['revision']})
        assert switched.status_code == 200
        task = client.get(f'/api/v1/article-tasks/{task["id"]}').json()['task']
        frozen = _freeze_publication(client, task)
        revision_id = frozen['revision']['id']
        repo = client.app.state.repository
        before = copy.deepcopy(repo.get_publication_revision(revision_id))
        task_before = client.get(f'/api/v1/article-tasks/{task["id"]}').json()
        url = f'/api/v1/publication-revisions/{revision_id}/clipboard'
        local = client.get(url).json()
        assert local['image_transport'] == 'embedded_data' and local['image_count'] > 0
        assert 'data:image/' in local['html'] and 'asset://' not in local['html']
        assert not calls
        assert client.post(url+'/wechat').status_code == 403
        assert client.post(url+'/wechat', headers={'X-Local-Intent':'local-operator','Origin':'https://untrusted.invalid'}).status_code == 403
        assert not calls
        ready = client.post(url+'/wechat', headers={'X-Local-Intent':'local-operator'})
        assert ready.status_code == 200, ready.text
        payload = ready.json()
        assert payload['draft_created'] is False and payload['image_transport'] == 'wechat_hosted'
        assert '127.0.0.1' not in payload['html'] and 'asset://' not in payload['html']
        assert calls and set(calls) == {'body-upload'}
        assert repo.get_publication_revision(revision_id) == before
        assert client.get(f'/api/v1/article-tasks/{task["id"]}').json() == task_before
        assert not repo.list_draft_operations(task['id'])
