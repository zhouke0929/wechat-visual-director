from __future__ import annotations

import json
import hashlib
import threading
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps

from .delivery import _responsive_delivery_document, animated_webp_notice, extract_delivery_body
from .delivery_markup import DeliveryMarkup
from .publication import render_frozen_asset_urls
from .theme_delivery import legacy_drawing_present


TOKEN_ENDPOINT = "https://api.weixin.qq.com/cgi-bin/token"
API_BASE = "https://api.weixin.qq.com/cgi-bin"
TOKEN_REJECTION_CODES = {40001, 40014, 42001}
MATERIAL_ENDPOINT = "material/add_material"
BODY_IMAGE_ENDPOINT = "media/uploadimg"


@dataclass(frozen=True)
class WechatPublishResult:
    status: str
    media_id: str | None
    error: dict[str, Any] | None


class _LocalDeliveryError(ValueError):
    def __init__(
        self,
        code: str = "frozen_image_invalid",
        message: str = "图片缺失或与定稿不符，请检查图片后重新保存最终版本。",
        *,
        stage: str = "preflight",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.stage = stage


@dataclass(frozen=True)
class _ImageUpload:
    asset: dict[str, Any]
    path: Path
    digest: str
    endpoint: str
    filename: str
    content_type: str
    convert_webp: bool

    def read(self) -> bytes:
        # Never retain the entire article in memory. Check again after preflight
        # in case an asset changed while waiting for WeChat or another upload.
        try:
            content = self.path.read_bytes()
            if hashlib.sha256(content).hexdigest() != self.digest:
                raise _LocalDeliveryError()
            if not self.convert_webp:
                return content
            with Image.open(BytesIO(content)) as image:
                image = ImageOps.exif_transpose(image)
                mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
                output = BytesIO()
                image.convert(mode).save(output, format="PNG", optimize=True)
                return output.getvalue()
        except (OSError, Image.DecompressionBombError) as exc:
            raise _LocalDeliveryError() from exc


def _plan_uploads(
    assets: list[dict[str, Any]],
    read_asset: Callable[[str], tuple[Path, str]],
    *,
    revision: dict[str, Any],
    sources: list[str],
    clipboard: bool,
) -> list[_ImageUpload]:
    """Check every selected frozen file before obtaining a token or uploading any file."""
    uploads = []
    animated_webps: set[str] = set()
    try:
        for asset in assets:
            path, mime = read_asset(asset["id"])
            filename = Path(asset.get("relative_filename") or path.name)
            with path.open("rb") as stream:
                header = stream.read(12)
                stream.seek(0)
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if asset.get("output_sha256") and digest != asset["output_sha256"]:
                raise _LocalDeliveryError()
            gif = header[:6] in (b"GIF87a", b"GIF89a")
            webp = header[:4] == b"RIFF" and header[8:12] == b"WEBP"
            if gif:
                if asset["asset_role"] == "cover":
                    raise _LocalDeliveryError("gif_cover_unsupported", "请使用静态封面后重新保存最终版本。")
                filename, mime = filename.with_suffix(".gif"), "image/gif"
            elif webp:
                with Image.open(path) as image:
                    if image.is_animated:
                        animated_webps.add(f'asset://{asset["asset_token"]}')
                        continue
                    image.load()
                filename, mime = filename.with_suffix(".png"), "image/png"
            elif mime.lower() in {"image/webp", "image/gif"} or filename.suffix.lower() in {".webp", ".gif"}:
                raise _LocalDeliveryError()
            # Keep uploadimg for static clipboard images. Both GIF flows use the
            # original file and permanent image URL tested with draft/add.
            endpoint = BODY_IMAGE_ENDPOINT if clipboard and not gif else MATERIAL_ENDPOINT
            uploads.append(_ImageUpload(asset, path, digest, endpoint, filename.name, mime, webp))
    except _LocalDeliveryError:
        raise
    except (OSError, LookupError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise _LocalDeliveryError() from exc
    if animated_webps:
        raise _LocalDeliveryError(
            "animated_webp_requires_gif",
            animated_webp_notice(revision, assets, sources, animated_webps, for_upload=True),
        )
    return uploads


class WechatApiError(RuntimeError):
    def __init__(self, errcode: int | None, errmsg: str, *, stage: str) -> None:
        super().__init__(errmsg)
        self.errcode = errcode
        self.errmsg = errmsg
        self.stage = stage


class WechatDraftPublisher:
    """Publish a frozen revision through the official WeChat API.

    Credentials are read from the process environment or the private local env
    file. Access tokens live in process memory only and are never returned by
    diagnostics or persisted in the task database.
    """

    def __init__(
        self,
        root: Path,
        *,
        env_file: Path | None = None,
        token_endpoint: str | None = None,
        api_base: str | None = None,
        requester: Callable[..., Any] = urllib.request.urlopen,
        timeout_seconds: int = 90,
        clock: Callable[[], float] = time.time,
        image_cache_get: Callable[[str], dict[str, Any] | None] | None = None,
        image_cache_set: Callable[[str, dict[str, Any], float], None] | None = None,
    ) -> None:
        self.root = root
        self.env_file_override = env_file
        self.token_endpoint = token_endpoint or os.environ.get(
            "VISUAL_DIRECTOR_WECHAT_TOKEN_ENDPOINT", TOKEN_ENDPOINT
        )
        self.api_base = (api_base or os.environ.get("VISUAL_DIRECTOR_WECHAT_API_BASE", API_BASE)).rstrip("/")
        self.requester = requester
        self.timeout_seconds = timeout_seconds
        self.clock = clock
        self._token_cache: dict[str, tuple[str, float]] = {}
        self._token_lock = threading.RLock()
        self._image_cache: dict[str, dict[str, Any]] = {}
        self._image_cache_get = image_cache_get
        self._image_cache_set = image_cache_set
        self._image_upload_lock = threading.RLock()

    def _upload_cached_image(self, token: str, upload: _ImageUpload, app_id: str | None) -> tuple[dict[str, Any], str]:
        purpose = "cover" if upload.asset["asset_role"] == "cover" else "body"
        # The old cache omitted the endpoint; do not consume those entries. An
        # uploadimg URL is not a permanent material, nor a valid cover receipt.
        identity = f"{self.api_base}/{upload.endpoint}|{app_id}|{purpose}|{upload.content_type}|{upload.digest}"
        key = hashlib.sha256(identity.encode()).hexdigest()
        with self._image_upload_lock:
            cached = (self._image_cache_get(key) if self._image_cache_get else self._image_cache.get(key)) if app_id else None
            if cached and cached["expires_at"] > self.clock():
                return cached["result"], token
            uploaded, token = self._upload_image_with_token_refresh(
                token, app_id=app_id, endpoint=upload.endpoint, filename=upload.filename,
                content_type=upload.content_type, content=upload.read(),
            )
            url = urllib.parse.urlsplit(str(uploaded.get("url") or ""))
            if url.scheme not in {"http", "https"} or not url.hostname or (purpose == "cover" and not uploaded.get("media_id")):
                raise ValueError("微信未返回有效图片地址，请重试图片准备")
            safe = {k: str(uploaded[k]) for k in ("url", "media_id") if uploaded.get(k)}
            if app_id:
                expires = self.clock() + 86400
                if self._image_cache_set:
                    self._image_cache_set(key, safe, expires)
                else:
                    self._image_cache[key] = {"result": safe, "expires_at": expires}
            return safe, token

    def prepare_clipboard_images(self, revision: dict[str, Any], assets: list[dict[str, Any]], read_asset: Callable[[str], tuple[Path, str]]) -> dict[str, Any]:
        """Explicit image-only action: does not create, modify, or retry a draft."""
        if legacy_drawing_present(revision.get("frozen_html", "")):
            return {"error": {"code": "theme_delivery_refresh_required", "message": "请先更新主题渲染并重新确认最终版本", "retryable": False}}
        # Only upload assets actually used by the copied body; exclude cover/unused files.
        body = extract_delivery_body(_responsive_delivery_document(revision["frozen_html"]))
        markup = DeliveryMarkup(body)
        sources = set(markup.image_sources)
        selected = [a for a in assets if a["asset_role"] != "cover" and f'asset://{a["asset_token"]}' in sources]
        if sources - {f'asset://{a["asset_token"]}' for a in selected}:
            return {"error": self._unresolved_body_image_error()}
        if not selected:
            return {"asset_urls": {}}
        if not self.status()["ready"]:
            return {"error": {"code": "wechat_publisher_not_ready", "message": "带图复制需要在本地设置中配置微信公众号连接；也可下载交付包手动上传图片。", "retryable": True}}
        urls: dict[str, str] = {}
        try:
            app_id = self._credentials()[0]
            uploads = _plan_uploads(selected, read_asset, revision=revision, sources=markup.image_sources, clipboard=True)
            token = self._access_token(expected_app_id=app_id)
            for upload in uploads:
                uploaded, token = self._upload_cached_image(token, upload, app_id)
                urls[upload.asset["id"]] = uploaded["url"]
        except (WechatApiError, urllib.error.URLError, TimeoutError, OSError, ValueError, HTTPException) as error:
            result = self._classified_error(error, stage="upload_image")
            return {"error": result.error}
        return {"asset_urls": urls}

    def _env_file(self) -> Path:
        if self.env_file_override is not None:
            return self.env_file_override
        configured = os.environ.get("VISUAL_DIRECTOR_ENV_FILE")
        return Path(configured).expanduser().resolve() if configured else self.root / ".env.local"

    @staticmethod
    def _read_env_file(path: Path) -> dict[str, str]:
        if not path.is_file():
            return {}
        values: dict[str, str] = {}
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
        return values

    def _credentials(self) -> tuple[str | None, str | None, str]:
        app_id = os.environ.get("WECHAT_APP_ID")
        app_secret = os.environ.get("WECHAT_APP_SECRET")
        if app_id and app_secret:
            return app_id, app_secret, "process_environment"
        values = self._read_env_file(self._env_file())
        app_id = values.get("WECHAT_APP_ID")
        app_secret = values.get("WECHAT_APP_SECRET")
        return app_id, app_secret, "local_env_file" if app_id and app_secret else "missing"

    def quick_status(self) -> dict[str, Any]:
        app_id, app_secret, source = self._credentials()
        configured = bool(app_id and app_secret)
        return {
            "schema_version": "publisher_quick_status.v0.3",
            "provider": "wechat_api",
            "transport": "built_in",
            "credentials_configured": configured,
            "credential_source": source,
            "ready_for_connection_probe": configured,
        }

    def status(self) -> dict[str, Any]:
        quick = self.quick_status()
        warnings: list[str] = []
        if not quick["credentials_configured"]:
            warnings.append("尚未在本机配置微信公众号 AppID 和 AppSecret。")
        return {
            "schema_version": "publisher_status.v0.3",
            **{key: quick[key] for key in ("provider", "transport", "credentials_configured", "credential_source")},
            "ready": quick["credentials_configured"],
            "warnings": warnings,
        }

    def _open_json(self, request: urllib.request.Request, *, stage: str) -> dict[str, Any]:
        def decode(raw: bytes) -> dict[str, Any]:
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("WeChat API response was not an object")
            return payload

        def error_code(payload: dict[str, Any]) -> int | None:
            code = payload.get("errcode")
            if code is None:
                return None
            if type(code) is int:
                return code
            if isinstance(code, str):
                return int(code)
            raise ValueError("WeChat API returned an invalid error code")

        try:
            response = self.requester(request, timeout=self.timeout_seconds)
            with response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            try:
                raw = error.read()
            except (OSError, HTTPException):
                raw = b""
            try:
                payload = decode(raw)
                code = error_code(payload)
            except ValueError:
                code = None
            if code not in (None, 0):
                raise WechatApiError(code, str(payload.get("errmsg") or "HTTP error"), stage=stage) from error
            # An HTTP failure without an explicit rejection cannot establish
            # whether the upstream processed draft/add.
            raise
        payload = decode(raw)
        code = error_code(payload)
        if code not in (None, 0):
            raise WechatApiError(code, str(payload.get("errmsg") or "WeChat API error"), stage=stage)
        return payload

    def _access_token(self, *, expected_app_id: str | None = None, rejected_token: str | None = None) -> str:
        # A concurrent upload must not race another refresh in this process.
        with self._token_lock:
            app_id, app_secret, _ = self._credentials()
            if expected_app_id is not None and app_id != expected_app_id:
                raise _LocalDeliveryError(
                    "wechat_account_changed", "公众号配置已切换，已停止本次操作。请核对公众号后重试。",
                    stage="token",
                )
            if not app_id or not app_secret:
                raise WechatApiError(None, "微信公众号 AppID 或 AppSecret 未配置", stage="token")
            # Reuse a concurrent refresh only for this account, never the rejected token.
            cached = self._token_cache.get(app_id)
            if cached and cached[0] != rejected_token and cached[1] > self.clock() + 120:
                return cached[0]
            return self._fetch_access_token(app_id, app_secret)

    def invalidate_token_cache(self) -> None:
        """A separate connection probe may have replaced our cached token."""
        with self._token_lock:
            self._token_cache.clear()

    def _fetch_access_token(self, app_id: str, app_secret: str) -> str:
        query = urllib.parse.urlencode(
            {"grant_type": "client_credential", "appid": app_id, "secret": app_secret}
        )
        request = urllib.request.Request(f"{self.token_endpoint}?{query}", method="GET")
        payload = self._open_json(request, stage="token")
        token = str(payload.get("access_token") or "")
        if not token:
            raise WechatApiError(None, "微信接口未返回 access_token", stage="token")
        expires_in = max(300, int(payload.get("expires_in") or 7200))
        self._token_cache[app_id] = (token, self.clock() + expires_in)
        return token

    @staticmethod
    def _multipart_image(filename: str, content_type: str, content: bytes) -> tuple[bytes, str]:
        boundary = f"----VisualDirector{uuid.uuid4().hex}"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="media"; filename="{Path(filename).name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("ascii")
        return body, f"multipart/form-data; boundary={boundary}"

    def _upload_image_with_token_refresh(
        self,
        token: str,
        *,
        app_id: str | None,
        endpoint: str,
        filename: str,
        content_type: str,
        content: bytes,
    ) -> tuple[dict[str, Any], str]:
        body, multipart_type = self._multipart_image(filename, content_type, content)

        def send(current_token: str) -> dict[str, Any]:
            params = {"access_token": current_token}
            if endpoint == MATERIAL_ENDPOINT:
                params["type"] = "image"
            request = urllib.request.Request(
                f"{self.api_base}/{endpoint}?{urllib.parse.urlencode(params)}",
                data=body,
                headers={"Content-Type": multipart_type, "Content-Length": str(len(body))},
                method="POST",
            )
            return self._open_json(request, stage="upload_image")

        try:
            return send(token), token
        except WechatApiError as error:
            if error.errcode not in TOKEN_REJECTION_CODES:
                raise
        refreshed = self._access_token(expected_app_id=app_id, rejected_token=token)
        return send(refreshed), refreshed

    def _create_draft(self, token: str, article: dict[str, Any]) -> dict[str, Any]:
        endpoint = f"{self.api_base}/draft/add?{urllib.parse.urlencode({'access_token': token})}"
        body = json.dumps({"articles": [article]}, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        return self._open_json(request, stage="create_draft")

    @staticmethod
    def _classified_error(error: BaseException, *, stage: str) -> WechatPublishResult:
        if isinstance(error, _LocalDeliveryError):
            return WechatPublishResult(
                status="failed", media_id=None,
                error={"code": error.code, "message": str(error), "retryable": False,
                       "details": {"stage": error.stage}},
            )
        if isinstance(error, WechatApiError):
            mapping = {
                40001: ("wechat_token_invalid", "微信访问凭据无效。连接检测成功不代表旧凭据仍有效；请检测连接后重试，并避免多个工具同时刷新同一公众号凭据。"),
                40014: ("wechat_token_invalid", "微信访问凭据无效，请检测连接后重试。"),
                42001: ("wechat_token_expired", "微信访问凭据已过期，请检测连接后重试。"),
                40113: ("wechat_image_format_unsupported", "微信不接受当前图片格式。静态 WebP 会自动转换；若仍失败，请替换为 PNG/JPEG 静态图片后重新确认最终版本。"),
                40013: ("wechat_credentials_invalid", "微信公众号 AppID 无效。"),
                40125: ("wechat_credentials_invalid", "微信公众号 AppSecret 无效。"),
                40164: ("wechat_ip_not_whitelisted", "当前公网出口 IP 未加入微信公众号白名单。"),
                45009: ("wechat_rate_limited", "微信公众号接口调用已达到频率限制，请稍后重试。"),
                45110: ("wechat_author_too_long", "作者字段超出微信公众号限制，请缩短后重试。"),
            }
            code, message = mapping.get(
                error.errcode,
                ("wechat_api_error", f"微信公众号接口返回错误（{error.errcode or 'unknown'}）。"),
            )
            if error.errcode == 40001 and error.stage == "token":
                code, message = "wechat_credentials_invalid", "获取微信访问凭据失败，请在本地设置核对公众号配置。"
            return WechatPublishResult(
                status="failed",
                media_id=None,
                error={
                    "code": code,
                    "message": message,
                    "retryable": error.errcode not in {40013, 40125, 40113} and not (error.errcode == 40001 and error.stage == "token"),
                    "details": {"errcode": error.errcode, "stage": error.stage},
                },
            )
        unknown = stage == "create_draft"
        return WechatPublishResult(
            status="unknown" if unknown else "failed",
            media_id=None,
            error={
                "code": "wechat_draft_result_unknown" if unknown else "wechat_network_error",
                "message": (
                    "未收到可确认的草稿结果。请先到公众号后台草稿箱核对，避免重复创建。"
                    if unknown
                    else "连接微信公众号接口失败，请检查网络后重试。"
                ),
                "retryable": not unknown,
                "details": {"stage": stage, "exception_type": type(error).__name__},
            },
        )

    @staticmethod
    def _unresolved_body_image_error() -> dict[str, Any]:
        return {
            "code": "body_asset_upload_failed",
            "message": "正文中有图片未进入冻结资产或未完成上传，请检查图片后重新保存。",
            "retryable": True,
        }

    def publish(
        self,
        revision: dict[str, Any],
        assets: list[dict[str, Any]],
        read_asset: Callable[[str], tuple[Path, str]],
        *,
        before_create: Callable[[], None] | None = None,
    ) -> WechatPublishResult:
        if legacy_drawing_present(revision.get("frozen_html", "")):
            return WechatPublishResult(
                status="failed", media_id=None,
                error={"code": "theme_delivery_refresh_required", "retryable": False,
                       "message": "此冻结稿包含旧版定位线稿，请返回工作台重新渲染并确认最终版本后再交付。"},
            )
        if not self.status()["ready"]:
            return WechatPublishResult(
                status="failed",
                media_id=None,
                error={
                    "code": "wechat_publisher_not_ready",
                    "message": "请先在本地设置中配置微信公众号 AppID 和 AppSecret，并检测连接。",
                    "retryable": True,
                },
            )
        article_body = extract_delivery_body(_responsive_delivery_document(revision["frozen_html"]))
        markup = DeliveryMarkup(article_body)
        body_sources = set(markup.image_sources)
        if body_sources - {f'asset://{a["asset_token"]}' for a in assets if a["asset_role"] != "cover"}:
            return WechatPublishResult(status="failed", media_id=None, error=self._unresolved_body_image_error())
        article_body = markup.normalize_empty_elements()
        selected = [a for a in assets if a["asset_role"] == "cover" or f'asset://{a["asset_token"]}' in body_sources]
        try:
            if sum(a["asset_role"] == "cover" for a in selected) != 1:
                raise _LocalDeliveryError("cover_upload_failed", "请检查封面后重新保存最终版本。")
            app_id = self._credentials()[0]
            uploads = _plan_uploads(selected, read_asset, revision=revision, sources=markup.image_sources, clipboard=False)
            token = self._access_token(expected_app_id=app_id)
        except (WechatApiError, urllib.error.URLError, TimeoutError, OSError, ValueError, HTTPException) as error:
            return self._classified_error(error, stage="token")

        token_to_url = {}
        cover_media_id: str | None = None
        try:
            for upload in uploads:
                asset = upload.asset
                uploaded, token = self._upload_cached_image(token, upload, app_id)
                image_url = str(uploaded.get("url") or "")
                if asset["asset_role"] == "cover":
                    cover_media_id = str(uploaded.get("media_id") or "") or None
                elif image_url:
                    token_to_url[asset["asset_token"]] = image_url
        except (WechatApiError, urllib.error.URLError, TimeoutError, OSError, ValueError, HTTPException) as error:
            return self._classified_error(error, stage="upload_image")
        if not cover_media_id:
            return WechatPublishResult(
                status="failed",
                media_id=None,
                error={"code": "cover_upload_failed", "message": "封面上传后未返回 media_id。", "retryable": True},
            )
        article_body = render_frozen_asset_urls(article_body, token_to_url)
        uploaded_urls = set(token_to_url.values())
        if any(source not in uploaded_urls for source in DeliveryMarkup(article_body).image_sources):
            return WechatPublishResult(status="failed", media_id=None, error=self._unresolved_body_image_error())

        metadata = revision["metadata"]
        article: dict[str, Any] = {
            "title": metadata["title"],
            "content": article_body,
            "thumb_media_id": cover_media_id,
            "show_cover_pic": 1 if metadata.get("show_cover_pic") else 0,
        }
        for source, target in (
            ("author", "author"),
            ("digest", "digest"),
            ("content_source_url", "content_source_url"),
        ):
            if metadata.get(source):
                article[target] = metadata[source]
        # Commit the uncertainty boundary before draft/add, not before uploads.
        # Never send if journaling fails. A token refresh stays in this attempt.
        if before_create is not None:
            before_create()
        try:
            try:
                payload = self._create_draft(token, article)
            except WechatApiError as error:
                if error.errcode not in TOKEN_REJECTION_CODES:
                    raise
                refreshed = self._access_token(expected_app_id=app_id, rejected_token=token)
                payload = self._create_draft(refreshed, article)
        except (WechatApiError, urllib.error.URLError, TimeoutError, OSError, ValueError, HTTPException) as error:
            return self._classified_error(error, stage="create_draft")
        media_id = payload.get("media_id")
        media_id = media_id.strip() if isinstance(media_id, str) else ""
        if not media_id:
            return WechatPublishResult(
                status="unknown",
                media_id=None,
                error={
                    "code": "wechat_draft_result_unknown",
                    "message": "微信接口未返回草稿 Media ID，请先到公众号后台核对。",
                    "retryable": False,
                    "details": {"stage": "create_draft"},
                },
            )
        return WechatPublishResult(status="succeeded", media_id=media_id, error=None)
