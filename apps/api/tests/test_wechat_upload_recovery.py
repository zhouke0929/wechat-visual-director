"""Transport regression tests: no live credentials or WeChat requests."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from http.client import IncompleteRead
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image
from fastapi.testclient import TestClient

from test_delivery import _assets, _revision, _Response
from test_api_workflow import _prepare_publication_ready_task, _freeze_publication
from visual_director.main import create_app
from visual_director.wechat_publisher import WechatDraftPublisher, WechatApiError


def publisher(tmp_path, request):
    p = WechatDraftPublisher(tmp_path, requester=request)
    p._credentials = lambda: ('test-account', 'test-secret', 'test')
    return p


@pytest.mark.parametrize('clipboard', [False, True])
@pytest.mark.parametrize('alpha', [False, True])
def test_webp_transport_conversion_preserves_source_and_alpha(tmp_path, clipboard, alpha):
    assets, paths = _assets(tmp_path)
    file = tmp_path / 'original.webp'
    Image.new('RGBA' if alpha else 'RGB', (32, 24), (220, 40, 30, 80) if alpha else (220, 40, 30)).save(file, 'WEBP', lossless=True)
    original = file.read_bytes()
    assets[1].update(content_type='image/webp', relative_filename=file.name, output_sha256=hashlib.sha256(original).hexdigest())
    paths['body-id'] = (file, 'image/webp')
    uploads = []
    def request(req, **kwargs):
        if '/token?' in req.full_url:
            return _Response({'access_token':'test-token'})
        if '/draft/add?' in req.full_url:
            return _Response({'media_id':'test-draft'})
        if b'cover.png' not in req.data:
            uploads.append(req)
        return _Response({'url':'https://mmbiz.qpic.cn/test','media_id':'test-media'})
    p = publisher(tmp_path, request)

    def deliver():
        if clipboard:
            assert p.prepare_clipboard_images(_revision(), assets, paths.__getitem__)['asset_urls']
        else:
            assert p.publish(_revision(), assets, paths.__getitem__).status == 'succeeded'

    deliver()
    wire = uploads[0].data
    assert b'filename="original.png"' in wire
    assert b'Content-Type: image/png' in wire
    raw = wire.split(b'\r\n\r\n', 1)[1].rsplit(b'\r\n--', 1)[0]
    with Image.open(BytesIO(raw)) as converted:
        assert converted.format == 'PNG' and converted.size == (32, 24)
        if alpha:
            assert converted.getpixel((0, 0))[3] == 80
    assert file.read_bytes() == original
    deliver()
    assert len(uploads) == 1


@pytest.mark.parametrize('code', [40001, 40014, 42001])
@pytest.mark.parametrize('stage', ['material', 'clipboard', 'draft'])
def test_explicit_token_rejection_refreshes_once(tmp_path, code, stage):
    assets, paths = _assets(tmp_path)
    tokens, rejected, creates = [], [], []
    def request(req, **kwargs):
        if '/token?' in req.full_url:
            tokens.append(1)
            return _Response({'access_token':f'test-token-{len(tokens)}','expires_in':7200})
        token = parse_qs(urlsplit(req.full_url).query)['access_token'][0]
        target = ('/draft/add?' if stage=='draft' else '/media/uploadimg?' if stage=='clipboard' else '/material/add_material?')
        if '/draft/add?' in req.full_url:
            creates.append(token)
        if target in req.full_url and not rejected:
            rejected.append(token)
            return _Response({'errcode':code,'errmsg':'test-only rejection'})
        if '/draft/add?' in req.full_url:
            return _Response({'media_id':'test-draft'})
        return _Response({'media_id':'test-image','url':'https://mmbiz.qpic.cn/test'})
    p = publisher(tmp_path, request)
    if stage=='clipboard':
        assert 'asset_urls' in p.prepare_clipboard_images(_revision(), assets, lambda id: paths[id])
        assert not creates
    else:
        assert p.publish(_revision(), assets, lambda id: paths[id]).status == 'succeeded'
    assert len(tokens) == 2


def test_persistent_rejection_stops_and_does_not_create_draft(tmp_path):
    assets, paths = _assets(tmp_path)
    calls = []
    def request(req, **kwargs):
        calls.append(urlsplit(req.full_url).path)
        if '/token?' in req.full_url:
            return _Response({'access_token':'test-token','expires_in':7200})
        return _Response({'errcode':40001,'errmsg':'must not leak test-token'})
    result = publisher(tmp_path, request).publish(_revision(), assets, lambda id:paths[id])
    assert result.status == 'failed' and result.error['code']=='wechat_token_invalid'
    assert calls.count('/cgi-bin/material/add_material') == 2
    assert '/cgi-bin/draft/add' not in calls
    assert 'test-token' not in json.dumps(result.error)


def test_token_requests_are_serialized_and_stale_rejections_reuse_refresh(tmp_path):
    calls = []
    def request(req, **kwargs):
        calls.append(1)
        return _Response({'access_token':f'test-token-{len(calls)}','expires_in':7200})
    p = publisher(tmp_path, request)
    with ThreadPoolExecutor(max_workers=12) as pool:
        assert set(pool.map(lambda _:p._access_token(), range(30))) == {'test-token-1'}
        assert set(pool.map(lambda _:p._access_token(rejected_token='test-token-1'), range(30))) == {'test-token-2'}
    assert len(calls)==2
    p.invalidate_token_cache()
    assert p._access_token()=='test-token-3'


@pytest.mark.parametrize('change_at', ['preflight', 'copy', 'draft'])
def test_account_switch_never_retries_or_caches_for_another_account(tmp_path, change_at):
    assets, paths = _assets(tmp_path)
    calls = []
    account = 'first-account'

    def read_asset(asset_id):
        nonlocal account
        if change_at == 'preflight':
            account = 'second-account'
        return paths[asset_id]

    def request(req, **kwargs):
        nonlocal account
        calls.append(urlsplit(req.full_url).path)
        assert account == 'first-account'
        if '/token?' in req.full_url:
            return _Response({'access_token':'first-token'})
        if change_at == 'copy' or '/draft/add?' in req.full_url:
            account = 'second-account'
            return _Response({'errcode':40014})
        return _Response({'media_id':'test-image', 'url':'https://mmbiz.qpic.cn/test'})

    p = publisher(tmp_path, request)
    p._credentials = lambda: (account, 'test-secret', 'test')
    if change_at == 'copy':
        error = p.prepare_clipboard_images(_revision(), assets, read_asset)['error']
        assert not p._image_cache
    else:
        result = p.publish(_revision(), assets, read_asset)
        assert result.status == 'failed'
        error = result.error
    assert error['code'] == 'wechat_account_changed'
    assert calls.count('/cgi-bin/token') == (0 if change_at == 'preflight' else 1)
    assert calls.count('/cgi-bin/draft/add') == (1 if change_at == 'draft' else 0)


def test_format_error_is_actionable_and_not_blindly_retryable():
    result = WechatDraftPublisher._classified_error(WechatApiError(40113,'private raw error',stage='upload_image'),stage='upload_image')
    assert result.error['code']=='wechat_image_format_unsupported'
    assert result.error['retryable'] is False
    assert 'private raw error' not in str(result.error)


@pytest.mark.parametrize('problem', ['animated_webp', 'changed', 'missing'])
def test_bad_last_asset_stops_both_transports_before_token(tmp_path, problem):
    assets, paths = _assets(tmp_path)
    revision = _revision()
    revision['frozen_html'] = revision['frozen_html'].replace('</main>', '<img src="asset://last" /></main>')
    # Deliberately label the animation PNG: inspect bytes, not just the suffix.
    path = tmp_path / 'last.png'
    first = Image.new('RGB', (24, 24), 'red')
    first.save(path, 'WEBP', save_all=True, append_images=[Image.new('RGB', (24, 24), 'blue')], duration=100, loop=0)
    assets.append({**assets[1], 'id':'last-id', 'asset_token':'last', 'relative_filename':path.name,
                   'output_sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    paths['last-id'] = (path, 'image/png')
    if problem == 'changed':
        first.save(path, 'PNG')
    elif problem == 'missing':
        path.unlink()
    p = publisher(tmp_path, lambda *a, **kw: pytest.fail('No token or upload before full preflight'))
    result = p.publish(revision, assets, paths.__getitem__, before_create=lambda:pytest.fail('No draft'))
    clipboard = p.prepare_clipboard_images(revision, assets, paths.__getitem__)
    assert result.status == 'failed' and result.error == clipboard['error']
    assert not result.error['retryable']
    assert result.error['details'] == {'stage':'preflight'}
    if problem == 'animated_webp':
        assert result.error['code'] == 'animated_webp_requires_gif'
        assert '原始 GIF' in result.error['message']
    else:
        assert result.error['code'] == 'frozen_image_invalid'


def test_old_animated_cover_is_not_a_numbered_original_or_uploaded_by_copy(tmp_path):
    assets, paths = _assets(tmp_path)
    path = tmp_path / 'private.webp'
    Image.new('RGB', (24, 24), 'red').save(
        path, 'WEBP', save_all=True, append_images=[Image.new('RGB', (24, 24), 'blue')], duration=100, loop=0,
    )
    for item in assets:
        paths[item['id']] = (path, 'image/webp')
        item['output_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    assets[1]['asset_role'] = 'source_body_image'
    service = publisher(tmp_path, lambda *a, **kw: pytest.fail('No requests expected'))
    draft = service.publish(_revision(), assets, paths.__getitem__)
    copy = service.prepare_clipboard_images(_revision(), assets, paths.__getitem__)
    assert '原图 1、封面 是动画 WebP' in draft.error['message']
    assert '封面请改用静图' in draft.error['message']
    assert '原图 1 是动画 WebP' in copy['error']['message']
    assert '封面' not in copy['error']['message']


@pytest.mark.parametrize("transport_error", [TimeoutError('test-timeout'), IncompleteRead(b'{', 42)])
def test_draft_transport_failure_after_explicit_rejection_remains_unknown(tmp_path, transport_error):
    assets,paths=_assets(tmp_path)
    creates=[]
    def request(req,**kwargs):
        if '/token?' in req.full_url:
            return _Response({'access_token':'test-token','expires_in':7200})
        if '/draft/add?' in req.full_url:
            creates.append(1)
            if len(creates)==1:
                return _Response({'errcode':40001,'errmsg':'test-rejection'})
            raise transport_error
        return _Response({'media_id':'test-image','url':'https://mmbiz.qpic.cn/test'})
    result=publisher(tmp_path,request).publish(_revision(),assets,lambda id:paths[id])
    assert result.status=='unknown' and not result.error['retryable']
    assert len(creates)==2


@pytest.mark.parametrize("reply", [
    b"<html>upstream error</html>", b"{}", b"[]", b'{"errcode":0}', b"",
])
def test_unconfirmed_http_draft_response_cannot_enable_retry(tmp_path, reply):
    assets, paths = _assets(tmp_path)
    drafts = []
    def request(req, **kwargs):
        if '/token?' in req.full_url:
            return _Response({'access_token': 'test-token', 'expires_in': 7200})
        if '/draft/add?' in req.full_url:
            drafts.append(req)
            raise HTTPError(req.full_url, 502, 'upstream error', None, BytesIO(reply))
        return _Response({'media_id': 'test-image', 'url': 'https://mmbiz.qpic.cn/test'})
    result = publisher(tmp_path, request).publish(_revision(), assets, lambda id: paths[id])
    assert result.status == "unknown"
    assert result.error["retryable"] is False
    assert len(drafts) == 1


@pytest.mark.parametrize("reply", [[], {"media_id": 123}, {"media_id": {"invalid": True}}])
def test_malformed_success_body_is_not_successful_draft(tmp_path, reply):
    assets, paths = _assets(tmp_path)
    def request(req, **kwargs):
        if '/token?' in req.full_url:
            return _Response({'access_token': 'test-token', 'expires_in': 7200})
        if '/draft/add?' in req.full_url:
            return _Response(reply)
        return _Response({'media_id': 'test-image', 'url': 'https://mmbiz.qpic.cn/test'})
    result = publisher(tmp_path, request).publish(_revision(), assets, lambda id: paths[id])
    assert result.status == "unknown"
    assert result.media_id is None


def test_wechat_saves_asset_protocol_as_prose_and_uploads_actual_image(tmp_path):
    assets, paths = _assets(tmp_path)
    articles = []
    revision = _revision()
    revision["frozen_html"] = revision["frozen_html"].replace(
        '<img src="asset://body-one" />',
        """<p>示例：src="asset://body-one"。</p><img src='asset://body-one' />""",
    )

    def request(req, **kwargs):
        if "/token?" in req.full_url:
            return _Response({"access_token": "test-token", "expires_in": 7200})
        if "/draft/add?" in req.full_url:
            articles.extend(json.loads(req.data)["articles"])
            return _Response({"media_id": "test-draft"})
        return _Response({"media_id": "test-image", "url": "https://mmbiz.qpic.cn/example"})

    service = publisher(tmp_path, request)
    result = service.publish(revision, assets, paths.__getitem__)
    assert result.status == "succeeded"
    assert len(articles) == 1
    assert '示例：src="asset://body-one"。' in articles[0]["content"]
    assert '<img src="https://mmbiz.qpic.cn/example" />' in articles[0]["content"]


@pytest.mark.parametrize("src", ["asset://missing", "asset://cover", "/api/v1/unresolved.png", ""])
def test_real_unresolved_image_blocks_both_wechat_paths_before_network(tmp_path, src):
    assets, paths = _assets(tmp_path)
    revision = _revision()
    revision["frozen_html"] = revision["frozen_html"].replace('src="asset://body-one"', f'src="{src}"')
    service = publisher(tmp_path, lambda *a, **kw: pytest.fail("No network request expected"))
    result = service.publish(revision, assets, paths.__getitem__)
    assert result.status == "failed" and result.error["code"] == "body_asset_upload_failed"
    assert service.prepare_clipboard_images(revision, assets, paths.__getitem__)["error"]["code"] == "body_asset_upload_failed"


@pytest.mark.parametrize("retry", [False, True])
def test_truncated_draft_response_enters_reconciliation_not_running(tmp_path, retry):
    calls = []

    def request(req, **kwargs):
        if '/token?' in req.full_url:
            return _Response({'access_token': 'test-token', 'expires_in': 7200})
        if '/draft/add?' not in req.full_url:
            return _Response({'media_id': 'test-image', 'url': 'https://mmbiz.qpic.cn/test'})
        calls.append(req)
        if retry and len(calls) == 1:
            return _Response({'errcode': 45009})
        class TruncatedResponse(_Response):
            def read(self, *args):
                raise IncompleteRead(b'{', 42)
        return TruncatedResponse({})

    with TestClient(create_app(str(tmp_path / 'audit.db'), wechat_publisher=publisher(tmp_path, request))) as client:
        task, _ = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task)
        revision = frozen['revision']
        response = client.post(f'/api/v1/publication-revisions/{revision["id"]}/wechat-draft',
                               headers={'Idempotency-Key': 'truncated-create'},
                               json={'expected_task_version': frozen['task']['version'], 'draft_slot': revision['suggested_draft_slot']})
        assert response.status_code == 200, response.text
        if retry:
            failed = response.json()
            assert failed['operation']['status'] == 'failed'
            response = client.post(f'/api/v1/draft-operations/{failed["operation"]["id"]}/wechat-retry',
                                   headers={'Idempotency-Key': 'truncated-retry'},
                                   json={'expected_task_version': failed['task']['version'], 'expected_operation_version': failed['operation']['version']})
        assert response.status_code == 200, response.text
        operation = response.json()['operation']
        assert operation['status'] == 'unknown'
        assert not operation['last_error']['retryable']
        assert len(calls) == (2 if retry else 1)


def test_connection_probe_invalidates_publisher_cache(tmp_path, monkeypatch):
    monkeypatch.setenv('VISUAL_DIRECTOR_ENV_FILE', str(tmp_path/'unused.env'))
    class Probe:
        def probe(self, *args):
            return {'ok':True,'code':'wechat_connection_ready'}
    p = publisher(tmp_path, lambda *a,**kw:pytest.fail('No external request expected'))
    p._token_cache['test-account']=('old-test-token',9999999999)
    with TestClient(create_app(str(tmp_path/'test.db'),wechat_publisher=p,wechat_connection_probe=Probe())) as client:
        result=client.post('/api/v1/settings/wechat-publisher/probe',headers={'X-Settings-Intent':'local-operator'})
        assert result.status_code==200
        assert not p._token_cache
        assert 'old-test-token' not in result.text


def test_parallel_frozen_asset_reads_and_upload_cache_writes(tmp_path):
    with TestClient(create_app(str(tmp_path/'test.db'))) as client:
        task, plan = _prepare_publication_ready_task(client)
        frozen = _freeze_publication(client, task)
        repo = client.app.state.repository
        assets = repo.list_publication_assets(frozen['revision']['id'])
        def action(index):
            asset = assets[index % len(assets)]
            path, mime = repo.get_publication_asset(asset['id'])
            assert path.is_file() and mime.startswith('image/')
            repo.save_wechat_image_upload(f'cache-{index}',{'url':'https://mmbiz.qpic.cn/test'},9999999999)
            assert repo.get_wechat_image_upload(f'cache-{index}')
            assert repo.list_publication_assets(frozen['revision']['id'])
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(action,range(160)))
        assert repo.connection.execute('PRAGMA quick_check').fetchone()[0]=='ok'
