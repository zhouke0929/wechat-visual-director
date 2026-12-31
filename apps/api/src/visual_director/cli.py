from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
import webbrowser
from contextlib import contextmanager
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from typing import Any, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, urlopen

from .version import TASK_WORKFLOW_CONTRACT_VERSION, application_version, runtime_identity
from .image_provider import IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION
from .image_import import SOURCE_MIME_TYPES
from .task_handoff import task_handoff
from .onboarding import DEFAULT_PUBLIC_IP_ENDPOINTS, PublicIpProbe
from .data_recovery import DATASET_DATABASE, DataRecoveryError, recover_dataset, scan_datasets
from .local_state import exclusive_lock, write_json
from .workbench_address import DEFAULT_API_BASE, DEFAULT_WEB_BASE, resolve_install_address, validate_address


CLI_SCHEMA_VERSION = "visual_director_cli.v0.2"
WORKBENCH_ID = "wechat_visual_director_workbench"


class CliError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int = 10,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.retryable = retryable
        self.details = details or {}

    def payload(self) -> dict[str, Any]:
        return {
            "ok": False,
            "schema_version": CLI_SCHEMA_VERSION,
            "error": {
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
                "details": self.details,
            },
        }


def _project_root() -> Path:
    explicit = os.environ.get("VISUAL_DIRECTOR_PROJECT_ROOT")
    if explicit:
        return Path(explicit).expanduser().resolve()
    return Path(__file__).resolve().parents[4]


def _runtime_home() -> Path:
    explicit = os.environ.get("VISUAL_DIRECTOR_HOME")
    path = Path(explicit).expanduser() if explicit else Path.home() / ".visual-director"
    path.mkdir(parents=True, exist_ok=True)
    (path / "logs").mkdir(exist_ok=True)
    return path


def _runtime_state_path() -> Path:
    return _runtime_home() / "runtime.json"


def _installation_summary() -> dict[str, Any]:
    project_root = _project_root()
    install_root_value = os.environ.get("VISUAL_DIRECTOR_INSTALL_ROOT")
    data_root_value = os.environ.get("VISUAL_DIRECTOR_DATA_ROOT")
    database_value = os.environ.get("VISUAL_DIRECTOR_DB")
    config_value = os.environ.get("VISUAL_DIRECTOR_ENV_FILE")
    if data_root_value:
        data_root = Path(data_root_value).expanduser().resolve()
    elif database_value:
        data_root = Path(database_value).expanduser().resolve().parent
    else:
        data_root = project_root / "apps" / "api" / "data"
    config_file = (
        Path(config_value).expanduser().resolve()
        if config_value
        else project_root / ".env.local"
    )
    return {
        "version": application_version(),
        "mode": "persistent" if install_root_value else "source",
        "persistent": bool(install_root_value),
        "install_root": (
            str(Path(install_root_value).expanduser().resolve())
            if install_root_value
            else None
        ),
        "app_root": str(project_root),
        "data_root": str(data_root),
        "config_file": str(config_file),
        "runtime_root": str(_runtime_home().resolve()),
    }


def _expected_runtime_identity(
    installation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    current = installation or _installation_summary()
    return runtime_identity(
        project_root=current["app_root"],
        database_path=Path(current["data_root"]) / "visual-director.db",
    )


def _runtime_identity_match(
    api_health: dict[str, Any] | None,
    installation: dict[str, Any] | None = None,
) -> tuple[bool, dict[str, Any], dict[str, Any] | None]:
    current = installation or _installation_summary()
    expected = _expected_runtime_identity(current)
    running = (
        api_health.get("runtime_identity")
        if isinstance(api_health, dict)
        and isinstance(api_health.get("runtime_identity"), dict)
        else None
    )
    if api_health is None:
        return False, expected, running
    if not current["persistent"]:
        return True, expected, running
    matches = bool(
        running
        and running.get("schema_version") == expected["schema_version"]
        and running.get("mode") == "persistent"
        and running.get("fingerprint") == expected["fingerprint"]
    )
    return matches, expected, running


def _raise_runtime_mismatch(
    *,
    api_base: str,
    expected: dict[str, Any],
    running: dict[str, Any] | None,
) -> None:
    raise CliError(
        "core_runtime_mismatch",
        "The selected address belongs to another Visual Director runtime. Check the installation before retrying.",
        exit_code=3,
        retryable=True,
        details={
            "api_base": api_base,
            "expected_mode": expected.get("mode"),
            "expected_data_root": expected.get("data_root"),
            "expected_database_path": expected.get("database_path"),
            "running_mode": (running or {}).get("mode"),
            "running_data_root": (running or {}).get("data_root"),
            "running_database_path": (running or {}).get("database_path"),
            "action": "stop_foreign_runtime",
        },
    )


def _install_history_path(installation: dict[str, Any]) -> Path:
    install_root = installation.get("install_root")
    if install_root:
        return Path(str(install_root)) / "config" / "install-history.json"
    return _project_root() / "config" / "install-history.json"


def _data_scan(args: argparse.Namespace) -> dict[str, Any]:
    installation = _installation_summary()
    datasets = scan_datasets(
        active_root=Path(installation["data_root"]),
        project_root=_project_root(),
        history_file=_install_history_path(installation),
        explicit=[Path(value) for value in args.candidate],
    )
    active = os.path.normcase(str(Path(installation["data_root"]).resolve()))
    return {
        "ok": True,
        "schema_version": "data_scan_result.v0.1",
        "active_data_root": installation["data_root"],
        "datasets": [
            item.as_dict() | {"active": os.path.normcase(str(item.root)) == active}
            for item in datasets
        ],
        "next_action": (
            "review_candidates"
            if any(item.exists and item.task_count > 0 for item in datasets)
            else "none"
        ),
    }


def _local_data_identity() -> dict[str, Any]:
    # _installation_summary creates runtime/logs. Inspect offline, even when
    # the active database or the workbench service is missing.
    data_root = os.environ.get("VISUAL_DIRECTOR_DATA_ROOT")
    database = os.environ.get("VISUAL_DIRECTOR_DB")
    try:
        root = Path(data_root).expanduser().resolve() if data_root else None
        identity = runtime_identity(database_path=database or (root / DATASET_DATABASE if root else None))
    except (OSError, RuntimeError, ValueError) as exc:
        raise CliError("backup_location_invalid", "无法确认本机数据位置，请检查工作台启动配置。", exit_code=2) from exc
    if root and database != ":memory:" and root != Path(identity["data_root"]):
        raise CliError("backup_data_root_conflict", "数据目录和数据库位置不一致，未操作本机数据。", exit_code=2)
    return identity


def _data_backups(args: argparse.Namespace) -> dict[str, Any]:
    from .backup_catalog import locate_backup, preview_backups

    identity = _local_data_identity()
    if args.locate is None:
        return {"ok": True, **preview_backups(identity)}
    location = locate_backup(identity, args.locate)
    if not location:
        raise CliError("backup_unavailable", "备份不存在或未通过核验，请重新查询备份。")
    return {"ok": True, "schema_version": "backup_location_result.v0.1", **location}


def _cleanup_backups(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    from .backup_cleanup import BackupCleanupError, cleanup_backups

    if not args.yes or len(args.preview_token) != 1 or not re.fullmatch("[a-f0-9]{64}", args.preview_token[0]):
        raise CliError("backup_cleanup_confirmation_required", "请先预览备份，并明确确认本次清理清单。", exit_code=2)
    try:
        result = cleanup_backups(_local_data_identity(), preview_token=args.preview_token[0], confirm=args.yes)
    except BackupCleanupError as exc:
        code = 2 if exc.code == "backup_cleanup_confirmation_required" else 5
        raise CliError(exc.code, exc.message, exit_code=code) from exc
    if result["status"] == "complete":
        return {"ok": True, **result}, 0
    error = {"code": "backup_cleanup_partial", "message": result["message"], "retryable": False}
    return {"ok": False, **result, "error": error}, 5


def _connection_address(api: str | None = None, web: str | None = None) -> tuple[str, str]:
    install = os.environ.get("VISUAL_DIRECTOR_INSTALL_ROOT")
    if not install:
        # A source checkout may run the development UI on a separate port.
        return (api or os.environ.get("VISUAL_DIRECTOR_API_BASE", DEFAULT_API_BASE),
                web or os.environ.get("VISUAL_DIRECTOR_WEB_BASE", DEFAULT_WEB_BASE))
    if api is None and web is None:
        # Shared Windows launchers have already resolved the active profile.
        api = os.environ.get("VISUAL_DIRECTOR_API_BASE")
        web = os.environ.get("VISUAL_DIRECTOR_WEB_BASE")
    try:
        return resolve_install_address(Path(install), api, web)
    except (OSError, ValueError) as exc:
        raise CliError("invalid_workbench_address", "本机工作台地址无效，请检查安装记录。", exit_code=2) from exc


def _unfinished_service() -> tuple[str, dict[str, str]]:
    # No implicit startup, --api-base override or fallback to a different profile.
    try:
        base, _ = validate_address(_connection_address()[0], None)
    except ValueError as exc:
        raise CliError("local_settings_required", "未完成稿只能在本机工作台操作，请检查启动配置。", exit_code=2) from exc
    expected = _local_data_identity()
    try:
        health = _request_json("GET", f"{_api_origin(base)}/health", timeout=5, local_only=True)
    except (CliError, HTTPException, OSError) as exc:
        raise CliError("service_unavailable", "请先启动对应的本机工作台，再查询未完成稿。", exit_code=3) from exc
    identity = health.get("runtime_identity")
    if (health.get("application") != WORKBENCH_ID or health.get("application_version") != application_version()
            or not isinstance(identity, dict) or identity.get("schema_version") != expected["schema_version"]
            or identity.get("fingerprint") != expected["fingerprint"]):
        raise CliError("core_runtime_mismatch", "本机工作台版本或数据位置不符，请核对后重新查询。", exit_code=3)
    return f"{base}/settings/unfinished", {
        "X-Settings-Intent": "local-operator", "X-Settings-Runtime": expected["fingerprint"],
    }


def _data_unfinished(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    cleanup = args.data_command == "cleanup-unfinished"
    if cleanup:
        from .unfinished_cleanup import UnfinishedCleanupError, validate_confirmation

        token = args.preview_token[0] if len(args.preview_token) == 1 else ""
        try:
            validate_confirmation(token, args.task_id, args.yes)
        except UnfinishedCleanupError as exc:
            raise CliError(exc.code, exc.message, exit_code=2) from exc
    base, headers = _unfinished_service()
    try:
        if not cleanup:
            preview = _request_json("GET", f"{base}/preview", headers=headers, timeout=120, local_only=True)
            return {"ok": True, **preview}, 0
        body = {"preview_token": token, "task_ids": args.task_id, "confirm": True}
        result = _request_json(
            "POST", f"{base}/cleanup", body=json.dumps(body).encode(), timeout=120, local_only=True,
            headers={**headers, "Content-Type": "application/json"},
        )
    except (CliError, HTTPException, OSError) as exc:
        if (isinstance(exc, CliError) and exc.exit_code == 5 and not exc.retryable
                and not exc.code.startswith("http_")):
            raise
        # The write may have succeeded; never replay a request after losing its receipt.
        message = "未能确认清理结果，请重新查询未完成稿，不要重复执行清理。" if cleanup else "未能查询未完成稿。"
        raise CliError("unfinished_result_unknown", message, exit_code=3, retryable=not cleanup) from exc
    if result.get("status") == "completed" and result.get("removed_count") == len(args.task_id):
        return {**result, "ok": True}, 0
    if result.get("status") == "partial" and result.get("message"):
        error = {"code": "unfinished_cleanup_partial", "message": result["message"], "retryable": False}
        return {**result, "ok": False, "error": error}, 5
    raise CliError("unfinished_result_unknown", "请重新查询未完成稿，不要重复执行清理。", exit_code=3)


def _data_recover(args: argparse.Namespace) -> dict[str, Any]:
    with _runtime_lock():
        return _recover_stopped(args)


def _recover_stopped(args: argparse.Namespace) -> dict[str, Any]:
    installation = _installation_summary()
    if _managed_process_active(_read_runtime_state()) or _probe_json(
        urljoin(f"{_api_origin(args.api_base)}/", "health"), timeout=1
    ) is not None:
        raise CliError(
            "services_must_be_stopped",
            "恢复数据前必须停止视觉主编服务，避免正在运行的 SQLite 连接写入旧数据",
            details={"action": "visual-director stop"},
        )
    install_root = installation.get("install_root")
    data_owner = Path(installation["data_root"]).parent
    backup_root = (
        Path(str(install_root)) / "backups"
        if install_root and data_owner == Path(str(install_root))
        else data_owner / "backups"
    )
    try:
        result = recover_dataset(
            source_root=Path(args.source),
            target_root=Path(installation["data_root"]),
            backup_root=backup_root,
            activate=args.activate,
            confirmed=args.yes,
        )
    except DataRecoveryError as exc:
        raise CliError(exc.code, exc.message, details=exc.details) from exc
    return {
        "ok": True,
        "schema_version": "data_recover_result.v0.1",
        **result,
        "next_action": "serve",
    }


def _host_skill_registration_summary() -> dict[str, Any]:
    explicit_home = os.environ.get("VISUAL_DIRECTOR_HOST_HOME")
    user_home = (
        Path(explicit_home).expanduser().resolve()
        if explicit_home
        else Path.home().resolve()
    )
    codex_root = user_home / ".codex" / "skills" / "wechat-visual-director"
    generic_root = user_home / ".agents" / "skills" / "wechat-visual-director"
    opencode_root = user_home / ".config" / "opencode" / "skills" / "wechat-visual-director"
    opencode_command = user_home / ".config" / "opencode" / "commands" / "wechat-visual-director.md"

    def registered(root: Path) -> bool:
        skill_file = root / "SKILL.md"
        if not skill_file.is_file():
            return False
        try:
            header = skill_file.read_text(encoding="utf-8")[:2048]
        except OSError:
            return False
        return bool(re.search(r"(?m)^name:\s*wechat-visual-director\s*$", header))

    codex_registered = registered(codex_root)
    generic_registered = registered(generic_root)
    opencode_registered = registered(opencode_root)
    return {
        "registered": codex_registered or generic_registered or opencode_registered,
        "codex": {
            "registered": codex_registered,
            "root": str(codex_root),
        },
        "generic": {
            "registered": generic_registered,
            "root": str(generic_root),
        },
        "opencode": {
            "registered": opencode_registered,
            "root": str(opencode_root),
            "slash_command_registered": opencode_command.is_file(),
            "command": str(opencode_command),
        },
    }


def _read_runtime_state() -> dict[str, Any]:
    path = _runtime_state_path()
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("processes", {}), dict):
            raise ValueError
        return payload
    except (OSError, ValueError) as exc:
        raise CliError("invalid_runtime_state", "无法核对运行记录，请检查本机工作台状态。", exit_code=3) from exc


@contextmanager
def _runtime_lock():
    with exclusive_lock(_runtime_home() / ".services.lock") as acquired:
        if not acquired:
            raise CliError("runtime_busy", "工作台正在启动、停止或恢复，请稍后重试。", exit_code=3, retryable=True)
        yield


def _managed_process_active(state: dict[str, Any]) -> bool:
    for service, raw_pid in state.get("processes", {}).items():
        try:
            command = _process_command_line(int(raw_pid))
        except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
            raise CliError("runtime_unknown", "无法核对旧工作台进程，请稍后重试。", exit_code=3) from exc
        if command and _command_matches_service(service, command):
            return True
    return False


def _api_origin(api_base: str) -> str:
    normalized = api_base.rstrip("/")
    suffix = "/api/v1"
    return normalized[: -len(suffix)] if normalized.endswith(suffix) else normalized


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _request_json(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10,
    local_only: bool = False,
) -> dict[str, Any]:
    request = Request(url, data=body, method=method, headers=headers or {})
    open_request = build_opener(ProxyHandler({}), _NoRedirect()).open if local_only else urlopen
    try:
        with open_request(request, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        if not isinstance(error, dict):
            error = {}
        code = str(error.get("code") or f"http_{exc.code}")
        exit_code = 4 if code == "preflight_blocked" else 5
        raise CliError(
            code,
            str(error.get("message") or f"请求失败（HTTP {exc.code}）"),
            exit_code=exit_code,
            retryable=bool(error.get("retryable", False)),
            details=error.get("details") if isinstance(error.get("details"), dict) else {},
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise CliError(
            "service_unavailable",
            f"无法连接本地视觉主编服务：{exc}",
            exit_code=3,
            retryable=True,
        ) from exc

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CliError(
            "invalid_service_response",
            "本地服务返回了无法识别的响应",
            exit_code=3,
            retryable=True,
        ) from exc
    if not isinstance(payload, dict):
        raise CliError("invalid_service_response", "本地服务响应格式错误", exit_code=3)
    return payload


def _probe_json(url: str, timeout: float = 1.5) -> dict[str, Any] | None:
    try:
        return _request_json("GET", url, timeout=timeout, local_only=bool(os.environ.get("VISUAL_DIRECTOR_INSTALL_ROOT")))
    except (CliError, HTTPException, OSError):
        return None


def _probe_http(url: str, timeout: float = 1.5) -> bool:
    try:
        request = Request(url, method="GET")
        with urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 500
    except (HTTPError, URLError, TimeoutError, OSError):
        return False


def _probe_web(url: str, timeout: float = 1.5) -> bool:
    health_url = urljoin(f"{url.rstrip('/')}/", "api/health")
    payload = _probe_json(health_url, timeout=timeout)
    return bool(
        payload
        and payload.get("application") == WORKBENCH_ID
        and payload.get("application_version") == application_version()
        and payload.get("task_workflow_contract_version") == TASK_WORKFLOW_CONTRACT_VERSION
    )


def _require_workflow_contract(health: dict[str, Any] | None, api_base: str) -> None:
    if health is None:
        raise CliError("service_unavailable", "无法连接工作台，请先启动本地服务。", exit_code=3, retryable=True)
    actual = health.get("task_workflow_contract_version")
    if actual != TASK_WORKFLOW_CONTRACT_VERSION:
        raise CliError("core_workflow_mismatch", "运行中的工作台不支持当前交稿协议，请更新并重启后重试。",
                       exit_code=3, retryable=True, details={
                           "api_base": api_base, "expected": TASK_WORKFLOW_CONTRACT_VERSION, "running": actual,
                       })


def _check_task_service(api_base: str) -> None:
    health = _probe_json(f"{_api_origin(api_base)}/health", timeout=5)
    _require_workflow_contract(health, api_base)
    if os.environ.get("VISUAL_DIRECTOR_INSTALL_ROOT"):
        matches, expected, running = _runtime_identity_match(health)
        if not matches:
            _raise_runtime_mismatch(api_base=api_base, expected=expected, running=running)


def _multipart_markdown(
    path: Path,
    *,
    article_type: str | None,
    account_id: str,
    allow_light_edits: bool = False,
) -> tuple[bytes, str]:
    boundary = f"----visual-director-{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    def field(name: str, value: str) -> None:
        chunks.extend(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
                value.encode("utf-8"),
                b"\r\n",
            ]
        )

    field("account_id", account_id)
    if article_type:
        field("article_type", article_type)
    if allow_light_edits:
        field("allow_light_edits", "true")
    chunks.extend(
        [
            f"--{boundary}\r\n".encode(),
            (
                f'Content-Disposition: form-data; name="markdown_file"; filename="{path.name}"\r\n'
                "Content-Type: text/markdown; charset=utf-8\r\n\r\n"
            ).encode("utf-8"),
            path.read_bytes(),
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
    )
    return b"".join(chunks), boundary


def _multipart_image_import(
    path: Path,
    *,
    request_id: str,
    expected_plan_revision: int,
    expected_image_revision: int | None,
    expected_cover_candidate_count: int | None,
    host_name: str,
    host_model: str,
) -> tuple[bytes, str]:
    fields = {
        "request_id": request_id, "expected_plan_revision": str(expected_plan_revision),
        "host_name": host_name, "host_model": host_model,
    }
    if expected_image_revision is not None:
        fields["expected_image_revision"] = str(expected_image_revision)
    if expected_cover_candidate_count is not None:
        fields["expected_cover_candidate_count"] = str(expected_cover_candidate_count)
    return _multipart_image(fields, path.name, path.read_bytes())


def _multipart_image(fields: dict[str, str], filename: str, content: bytes) -> tuple[bytes, str]:
    boundary = f"----visual-director-{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    for name, value in fields.items():
        chunks.extend(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
                value.encode("utf-8"),
                b"\r\n",
            ]
        )

    content_type = SOURCE_MIME_TYPES.get(Path(filename).suffix.lower(), "application/octet-stream")
    chunks.extend(
        [
            f"--{boundary}\r\n".encode(),
            (
                f'Content-Disposition: form-data; name="image_file"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode("utf-8"),
            content,
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
    )
    return b"".join(chunks), boundary


def _multipart_theme_pack(path: Path, fields: dict[str, str]) -> tuple[bytes, str]:
    boundary = f"----visual-director-{uuid.uuid4().hex}"
    content_types = {
        ".json": "application/json",
        ".zip": "application/zip",
        ".vdtheme": "application/zip",
    }
    content_type = content_types.get(path.suffix.lower(), "application/octet-stream")
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields.items()
    ]
    body = b"".join(
        [
            *parts,
            f"--{boundary}\r\n".encode(),
            (
                f'Content-Disposition: form-data; name="theme_file"; filename="{path.name}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode("utf-8"),
            path.read_bytes(),
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
    )
    return body, boundary


def _spawn_detached(
    command: list[str],
    *,
    cwd: Path,
    log_name: str | None,
    extra_env: dict[str, str] | None = None,
) -> int:
    runtime = _runtime_home()
    launch_command = _platform_launch_command(command)
    log = (runtime / "logs" / log_name).open("ab") if log_name else None
    try:
        child_env = os.environ.copy()
        child_env.update(extra_env or {})
        kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "stdin": subprocess.DEVNULL,
            "stdout": log or subprocess.DEVNULL,
            "stderr": subprocess.STDOUT if log else subprocess.DEVNULL,
            "env": child_env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NO_WINDOW
            )
        else:
            kwargs["start_new_session"] = True
        process = subprocess.Popen(launch_command, **kwargs)
    finally:
        if log is not None:
            log.close()
    return process.pid


def _service_python_executable(
    executable: str | Path | None = None,
    *,
    platform_name: str | None = None,
) -> str:
    current = Path(executable or sys.executable).expanduser()
    if not current.is_absolute():
        current = Path.cwd() / current
    if (platform_name or os.name) == "nt":
        no_console = current.with_name("pythonw.exe")
        if no_console.is_file():
            return str(no_console)
    return str(current)


def _platform_launch_command(command: list[str]) -> list[str] | str:
    if os.name != "nt" or Path(command[0]).suffix.lower() not in {".cmd", ".bat"}:
        return command
    # Passing the command tail as a separate Popen argument makes cmd.exe strip
    # the first quote in paths such as "TRAE SOLO CN\...\pnpm.CMD". Build one
    # Windows command line so cmd receives the documented /s /c quoting form:
    # cmd.exe /d /s /c ""C:\path with spaces\pnpm.cmd" dev ..."
    comspec = os.environ.get("COMSPEC", "cmd.exe")
    return (
        f"{subprocess.list2cmdline([comspec])} /d /s /c "
        f'"{subprocess.list2cmdline(command)}"'
    )


def _listening_process_id(port: int) -> int | None:
    if os.name != "nt":
        return None
    script = (
        f"$c = Get-NetTCPConnection -State Listen -LocalPort {int(port)} "
        "-ErrorAction SilentlyContinue | Select-Object -First 1; "
        "if ($null -ne $c) { [Console]::Out.Write($c.OwningProcess) }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        )
        value = result.stdout.strip()
        return int(value) if result.returncode == 0 and value.isdigit() else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _wait_until(check: Any, *, timeout: float, label: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.25)
    raise CliError(
        "service_start_timeout",
        f"{label}未能在 {int(timeout)} 秒内启动，请检查本地日志",
        exit_code=3,
        retryable=True,
        details={"log_dir": str(_runtime_home() / "logs")},
    )


def _ensure_services(api_base: str, web_base: str, *, timeout: float = 45) -> dict[str, Any]:
    with _runtime_lock():
        return _start_or_reuse(api_base, web_base, timeout=timeout)


def _start_or_reuse(api_base: str, web_base: str, *, timeout: float) -> dict[str, Any]:
    previous = _read_runtime_state()
    installation = _installation_summary()
    changed = (previous.get("api_base"), previous.get("web_base")) != (api_base, web_base)
    if installation["persistent"] and changed and _managed_process_active(previous):
        raise CliError(
            "runtime_address_conflict", "这套工作台已在其他地址运行，请先停止旧服务再更换端口。",
            exit_code=3, details={"action": "visual-director stop", "requested": web_base},
        )
    api_health_url = urljoin(f"{_api_origin(api_base)}/", "health")
    api_health = _probe_json(api_health_url)
    started: dict[str, int] = {}
    root = _project_root()

    running_version = str((api_health or {}).get("application_version") or "")
    running_settings_schema = str(
        (api_health or {}).get("image_provider_settings_schema_version") or ""
    )
    if (
        api_health is not None
        and os.environ.get("VISUAL_DIRECTOR_INSTALL_ROOT")
        and (
            running_version != application_version()
            or running_settings_schema != IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION
        )
    ):
        raise CliError(
            "core_version_mismatch",
            "The running Visual Director API is not the installed build. Stop the old local service, then retry.",
            exit_code=3,
            retryable=True,
            details={
                "installed_version": application_version(),
                "running_version": running_version,
                "expected_settings_schema": IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION,
                "running_settings_schema": running_settings_schema or None,
                "api_base": api_base,
            },
        )

    runtime_match, expected_runtime, running_runtime = _runtime_identity_match(
        api_health, installation
    )
    if api_health is not None and installation["persistent"] and not runtime_match:
        _raise_runtime_mismatch(
            api_base=api_base,
            expected=expected_runtime,
            running=running_runtime,
        )

    if api_health is None:
        api_dir = root / "apps" / "api"
        if not (api_dir / "pyproject.toml").exists():
            raise CliError(
                "project_layout_missing",
                "找不到视觉主编 API 目录；请从完整 GitHub 仓库运行",
                exit_code=2,
                details={"expected": str(api_dir)},
            )
        api_port = _port_from_url(_api_origin(api_base), 80)
        host = "::1" if urlsplit(api_base).hostname == "::1" else "127.0.0.1"
        if installation["persistent"]:
            if not changed and _managed_process_active(previous):
                raise CliError("runtime_busy", "工作台正在运行但尚未就绪，请稍后重试。", exit_code=3, retryable=True)
            try:
                with socket.create_connection((host, api_port), timeout=1):
                    raise CliError("runtime_port_in_use", "本机端口已被占用，请核对运行中的服务。", exit_code=3)
            except OSError:
                pass
        api_command = [
            _service_python_executable(),
            "-m",
            "visual_director.service_host",
            "--host",
            host,
            "--port",
            str(api_port),
            "--log-file",
            str(_runtime_home() / "logs" / "api.log"),
        ]
        started["api"] = _spawn_detached(
            api_command,
            cwd=api_dir,
            log_name=None,
        )
        # Even a slow or failed startup must remain stoppable.
        state = {
            "schema_version": "runtime_state.v0.2",
            "started_at": datetime.now(UTC).isoformat(),
            "processes": started,
            "commands": {"api": api_command},
            "api_base": api_base,
            "web_base": web_base,
        }
        write_json(_runtime_state_path(), state)
        _wait_until(lambda: _probe_json(api_health_url) is not None, timeout=timeout, label="API")
        listener = _listening_process_id(api_port)
        if listener and listener != started["api"] and _matches_recorded_service(
            "api", _process_command_line(listener) or "", state
        ):
            started["api"] = listener
            write_json(_runtime_state_path(), state)
        api_health = _probe_json(api_health_url)

    runtime_match, expected_runtime, running_runtime = _runtime_identity_match(
        api_health, installation
    )
    if installation["persistent"] and not runtime_match:
        _raise_runtime_mismatch(
            api_base=api_base,
            expected=expected_runtime,
            running=running_runtime,
        )

    # Alpha.16 serves the static workbench from the same FastAPI process.
    web_ready = _probe_web(web_base)

    running_version = str((api_health or {}).get("application_version") or "")
    running_settings_schema = str(
        (api_health or {}).get("image_provider_settings_schema_version") or ""
    )
    if (
        running_version != application_version()
        or running_settings_schema != IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION
    ):
        raise CliError(
            "core_version_mismatch",
            "The running Visual Director API is not the current build. Stop the old local service, then retry.",
            exit_code=3,
            retryable=True,
            details={
                "installed_version": application_version(),
                "running_version": running_version or None,
                "expected_settings_schema": IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION,
                "running_settings_schema": running_settings_schema or None,
                "api_base": api_base,
            },
        )

    _require_workflow_contract(api_health, api_base)
    if not web_ready:
        raise CliError(
            "workbench_build_missing",
            "API 已启动，但未找到与当前版本匹配的静态工作台",
            exit_code=2,
            retryable=True,
            details={
                "action": "重新运行安装程序以生成或安装 apps/web/dist",
                "web_base": web_base,
                "expected_version": application_version(),
            },
        )

    return {"api_health": api_health or {}, "web_ready": web_ready, "started": started}


def _port_from_url(url: str, default: int) -> int:
    from urllib.parse import urlparse

    parsed = urlparse(url)
    return parsed.port or default


def _process_command_line(pid: int) -> str | None:
    try:
        return _read_process_command(pid)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CliError("runtime_unknown", "无法核对旧工作台进程，请稍后重试。", exit_code=3, retryable=True) from exc


def _read_process_command(pid: int) -> str | None:
    if pid <= 0:
        return None
    if os.name == "nt":
        script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}' -ErrorAction Stop; "
            "if ($null -eq $p) { [Console]::Out.Write('ABSENT'); exit 0 }; "
            "[Console]::Out.Write($p.CommandLine)"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        )
        value = result.stdout.strip()
        if result.returncode or not value:
            raise OSError("Could not verify process identity")
        return None if value == "ABSENT" else value
    proc_cmdline = Path(f"/proc/{pid}/cmdline")
    if proc_cmdline.is_file():
        try:
            return proc_cmdline.read_bytes().replace(b"\0", b" ").decode("utf-8", errors="replace").strip() or None
        except FileNotFoundError:
            return None
    result = subprocess.run(
        ["ps", "-ww", "-p", str(pid), "-o", "command="],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        check=False,
    )
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    # ps cannot distinguish a missing PID from an inaccessible one by stdout.
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    raise OSError("Could not verify process identity")


def _command_matches_service(service: str, command_line: str) -> bool:
    normalized = command_line.lower().replace("\\", "/")
    if service == "api":
        legacy = "uvicorn" in normalized and "visual_director.main:app" in normalized
        silent_host = "visual_director.service_host" in normalized
        return legacy or silent_host
    if service == "web":
        is_start_command = " dev" in normalized or " start" in normalized
        return is_start_command and ("pnpm" in normalized or "next" in normalized)
    return False


def _matches_recorded_service(service: str, command_line: str, state: dict[str, Any]) -> bool:
    # A recycled PID can point at another installation of the very same module.
    if not _command_matches_service(service, command_line):
        return False
    command = command_line.replace('"', "")
    if service == "web" or "visual_director.service_host" not in command:
        # Old pnpm / uvicorn hosts didn't have a per-install log argument.
        # A generic name alone is never proof that we own the listener.
        commands = state.get("commands")
        saved = commands.get(service) if isinstance(commands, dict) else None
        return bool(isinstance(saved, list) and all(isinstance(arg, str) for arg in saved)
                    and " ".join(saved) == command and str(_project_root()) in command)
    try:
        # Older source checkouts could serve their UI on a separate port.
        api, _ = validate_address(state["api_base"], None)
    except (KeyError, ValueError):
        return False
    port = _port_from_url(api, 80)
    if not re.search(rf"(?:^|\s)--port(?:=|\s+){port}(?:\s|$)", command):
        return False
    log_path = re.search(r"\s--log-file\s+(.+)$", command)
    return bool(log_path and Path(log_path[1]) == _runtime_home() / "logs" / "api.log")


def _terminate_process_tree(pid: int) -> tuple[bool, str]:
    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        message = (result.stdout or result.stderr).strip()
        return result.returncode == 0, message
    try:
        os.killpg(os.getpgid(pid), 15)
    except (ProcessLookupError, PermissionError, OSError) as exc:
        return False, str(exc)
    return True, "terminated"


def _stop_services() -> tuple[dict[str, Any], int]:
    with _runtime_lock():
        return _stop_recorded_services()


def _stop_recorded_services() -> tuple[dict[str, Any], int]:
    state = _read_runtime_state()
    processes = state.get("processes", {}) if isinstance(state.get("processes"), dict) else {}
    if not processes:
        return {
            "ok": True,
            "schema_version": "stop_result.v0.1",
            "stopped": {},
            "already_stopped": True,
            "refused": {},
        }, 0

    stopped: dict[str, int] = {}
    absent: dict[str, int] = {}
    refused: dict[str, dict[str, Any]] = {}
    remaining = dict(processes)
    for service, raw_pid in processes.items():
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            refused[service] = {"pid": raw_pid, "reason": "invalid_pid"}
            continue
        command_line = _process_command_line(pid)
        if command_line is None:
            absent[service] = pid
            remaining.pop(service, None)
            continue
        if not _matches_recorded_service(service, command_line, state):
            refused[service] = {
                "pid": pid,
                "reason": "process_identity_mismatch",
            }
            continue
        success, message = _terminate_process_tree(pid)
        if success:
            stopped[service] = pid
            remaining.pop(service, None)
        else:
            refused[service] = {"pid": pid, "reason": "termination_failed", "message": message}

    state["processes"] = remaining
    if remaining:
        write_json(_runtime_state_path(), state)
    elif _runtime_state_path().exists():
        _runtime_state_path().unlink()
    payload = {
        "ok": not refused,
        "schema_version": "stop_result.v0.1",
        "stopped": stopped,
        "not_running": absent,
        "already_stopped": not stopped and bool(absent),
        "refused": refused,
    }
    return payload, 0 if not refused else 6


def _doctor(api_base: str, web_base: str) -> tuple[dict[str, Any], int]:
    api_health = _probe_json(urljoin(f"{_api_origin(api_base)}/", "health"))
    web_reachable = _probe_http(web_base)
    web_ready = _probe_web(web_base)
    installation = _installation_summary()
    running_version = (
        str((api_health or {}).get("application_version") or "")
        if api_health is not None
        else None
    )
    running_settings_schema = str(
        (api_health or {}).get("image_provider_settings_schema_version") or ""
    )
    contract_match = (
        running_settings_schema == IMAGE_PROVIDER_SETTINGS_SCHEMA_VERSION
        if api_health is not None and installation["persistent"]
        else api_health is not None
    )
    version_match = (
        running_version == installation["version"] and contract_match
        if api_health is not None and installation["persistent"]
        else api_health is not None
    )
    runtime_match, expected_runtime, running_runtime = _runtime_identity_match(
        api_health, installation
    )
    installation["running_version"] = running_version
    installation["version_match"] = version_match
    installation["runtime_match"] = runtime_match
    installation["expected_runtime_fingerprint"] = expected_runtime.get("fingerprint")
    installation["running_runtime_fingerprint"] = (running_runtime or {}).get("fingerprint")
    installation["running_mode"] = (running_runtime or {}).get("mode")
    installation["running_data_root"] = (running_runtime or {}).get("data_root")
    installation["running_database_path"] = (running_runtime or {}).get("database_path")
    installation["running_task_count"] = (running_runtime or {}).get("task_count")
    workflow_match = (api_health or {}).get("task_workflow_contract_version") == TASK_WORKFLOW_CONTRACT_VERSION
    trusted_core = api_health is not None and version_match and runtime_match and workflow_match
    host_skill = _host_skill_registration_summary()
    wechat_publisher_status = (
        _probe_json(f"{api_base.rstrip('/')}/publishers/wechat/status", timeout=10)
        if trusted_core
        else None
    )
    preference_response = (
        _probe_json(f"{api_base.rstrip('/')}/settings/setup-preferences", timeout=3)
        if trusted_core
        else None
    )
    setup_preferences = (
        preference_response.get("settings")
        if isinstance(preference_response, dict)
        and isinstance(preference_response.get("settings"), dict)
        else {}
    )
    onboarding = preference_response.get("onboarding") if isinstance(preference_response, dict) else None
    if not isinstance(onboarding, dict):
        onboarding = {}
    warnings: list[str] = []
    if api_health is None:
        warnings.append("core_api_not_running")
    elif installation["persistent"] and not runtime_match:
        warnings.append("core_runtime_mismatch")
    if api_health is not None and not workflow_match:
        warnings.append("core_workflow_mismatch")
    if api_health is not None and installation["persistent"] and not version_match:
        warnings.append("core_version_mismatch")
        if not contract_match:
            warnings.append("core_contract_mismatch")
    if not web_ready:
        warnings.append(
            "workbench_version_mismatch" if web_reachable else "workbench_not_running"
        )
    if installation["persistent"] and not host_skill["registered"]:
        warnings.append("host_skill_not_registered")
    image_provider = str((api_health or {}).get("image_provider") or "none")
    text_planner_provider = str((api_health or {}).get("text_planner_provider") or "none")
    text_planner_configured = bool((api_health or {}).get("text_planner_configured", False))
    if image_provider == "mock":
        warnings.append("image_generation_mock_only")
    elif image_provider == "manual":
        warnings.append("image_generation_manual_only")
    core_ready = trusted_core
    ok = core_ready and web_ready
    target_mode = str(setup_preferences.get("target_mode") or "typeset_only")
    image_ready = bool(
        (api_health or {}).get("image_provider_configured", False)
        and image_provider not in {"none", "mock", "manual"}
    )
    wechat_ready = bool((wechat_publisher_status or {}).get("ready", False))
    setup_complete = bool(
        api_health is not None
        and (target_mode == "typeset_only" or image_ready)
        and (target_mode != "full_delivery" or wechat_ready)
    )
    setup_next_action = (
        "start_services"
        if api_health is None
        else "configure_image_provider"
        if target_mode in {"images", "full_delivery"} and not image_ready
        else "configure_wechat_publisher"
        if target_mode == "full_delivery" and not wechat_ready
        else "create_article"
    )
    payload = {
        "ok": ok,
        "schema_version": "doctor_result.v0.1",
        "core_ready": core_ready,
        "workbench_ready": web_ready,
        "installation": installation,
        "capabilities": {
            "image_generation": bool(
                (api_health or {}).get("image_provider_configured", False)
                and image_provider not in {"none", "mock"}
            ),
            "mock_image_candidates": image_provider == "mock",
            "host_agent_text_planning": core_ready,
            "host_light_edits": core_ready and api_health.get("host_light_edits") is True,
            "host_skill_registered": bool(host_skill["registered"]),
            "wechat_draft": bool((wechat_publisher_status or {}).get("ready", False)),
            "rich_copy": core_ready,
            "bundle_export": core_ready,
        },
        "planners": {
            "text": {
                "provider": text_planner_provider,
                "model": (api_health or {}).get("text_planner_model"),
                "configured": text_planner_configured,
            }
        },
        "host_integrations": {"skill": host_skill},
        "publishers": {"wechat": wechat_publisher_status},
        "setup": {
            "target_mode": target_mode,
            "complete_for_target": setup_complete,
            "next_action": setup_next_action,
            "settings_url": f"{web_base.rstrip('/')}/settings",
            "onboarding_pending": onboarding.get("pending", False),
            "first_run_guide": onboarding.get("guide") if onboarding.get("pending") else None,
        },
        "warnings": warnings,
        "api_base": api_base,
        "web_base": web_base,
    }
    return payload, 0 if ok else 3


def _network_public_ip() -> tuple[dict[str, Any], int]:
    configured = os.environ.get("VISUAL_DIRECTOR_PUBLIC_IP_ENDPOINTS", "")
    endpoints = tuple(item.strip() for item in configured.split(",") if item.strip())
    result = PublicIpProbe(endpoints=endpoints or DEFAULT_PUBLIC_IP_ENDPOINTS).probe()
    return result, 0 if result.get("ok") else 7


def _default_task_idempotency_key(args: argparse.Namespace, markdown_path: Path) -> str:
    if args.idempotency_key:
        return str(args.idempotency_key)
    if getattr(args, "new_task", False):
        return f"cli-task-{uuid.uuid4()}"
    digest = hashlib.sha256()
    digest.update(markdown_path.read_bytes())
    digest.update(b"\0")
    digest.update(str(args.account_id).encode("utf-8"))
    digest.update(b"\0")
    digest.update(str(args.article_type or "auto").encode("utf-8"))
    # Keep original-only tasks replayable across upgrades, separate from editable ones.
    if args.allow_light_edits:
        digest.update(b"\0allow_light_edits")
    return f"cli-task-{digest.hexdigest()}"


def _review_url(web_base: str, review_path: object, task_id: str) -> str | None:
    """The API grants a review path only after an actual plan has been saved."""
    return f"{web_base.rstrip('/')}{review_path}" if review_path == f"/tasks/{task_id}" else None


def _create_task(args: argparse.Namespace) -> dict[str, Any]:
    markdown_path = Path(args.file).expanduser().resolve()
    if not markdown_path.exists() or not markdown_path.is_file():
        raise CliError(
            "input_file_not_found",
            "找不到 Markdown 文件",
            exit_code=2,
            details={"path": str(markdown_path)},
        )
    if markdown_path.suffix.lower() not in {".md", ".markdown"}:
        raise CliError("unsupported_media_type", "只支持 .md 或 .markdown 文件", exit_code=2)
    if markdown_path.stat().st_size > 2 * 1024 * 1024:
        raise CliError("file_too_large", "Markdown 文件不能超过 2MB", exit_code=2)

    if not args.no_start:
        _ensure_services(args.api_base, args.web_base, timeout=args.start_timeout)
    else:
        _check_task_service(args.api_base)

    body, boundary = _multipart_markdown(
        markdown_path,
        article_type=args.article_type,
        account_id=args.account_id,
        allow_light_edits=args.allow_light_edits,
    )
    payload = _request_json(
        "POST",
        f"{args.api_base.rstrip('/')}/article-tasks",
        body=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Idempotency-Key": _default_task_idempotency_key(args, markdown_path),
        },
        timeout=30,
    )
    task = payload.get("task")
    summary = payload.get("input_summary")
    if not isinstance(task, dict) or not isinstance(summary, dict):
        raise CliError("invalid_service_response", "任务创建响应缺少必要字段", exit_code=3)
    preflight = summary.get("preflight_report") if isinstance(summary.get("preflight_report"), dict) else {}
    planning_allowed = bool(preflight.get("planning_allowed", False))
    task_id = str(task.get("id") or "")
    review_url = _review_url(args.web_base, payload.get("review_path"), task_id)
    opened = bool(webbrowser.open(review_url, new=2)) if args.open and review_url else False
    next_action = task_handoff(task, reviewable=bool(review_url), planning_allowed=planning_allowed).next_action
    return {
        "ok": True,
        "schema_version": "task_create_result.v0.3",
        "task_id": task_id,
        "status": task.get("status"),
        "preflight_status": preflight.get("status"),
        "planning_allowed": planning_allowed,
        "draft_creation_allowed": bool(preflight.get("draft_creation_allowed", False)),
        "findings": [
            {
                "code": finding.get("code"),
                "message": finding.get("message"),
                "resolution_policy": finding.get("resolution_policy"),
                "planning_blocking": bool(finding.get("planning_blocking", False)),
                "draft_blocking": bool(finding.get("draft_blocking", False)),
                "block_id": finding.get("block_id"),
                "details": finding.get("details"),
            }
            for finding in preflight.get("findings", [])
            if isinstance(finding, dict) and not finding.get("resolved_at")
        ],
        "idempotency_replayed": bool(payload.get("idempotency_replayed", False)),
        "review_url": review_url,
        "opened": opened,
        "next_action": next_action,
        "command_completed": True,
        "background_service": True,
    }


def _task_list(args: argparse.Namespace) -> dict[str, Any]:
    query = urlencode({"page": args.page, "page_size": args.page_size, "q": args.query,
                       **({"scope": "all"} if args.include_unplanned else {})})
    payload = _request_json("GET", f"{args.api_base.rstrip('/')}/article-tasks?{query}", timeout=15)
    if not isinstance(payload.get("items"), list) or "total" not in payload:
        raise CliError("task_search_unavailable", "当前服务不支持任务检索，请打开最近任务，或升级工作台。", exit_code=3)
    return {
        "ok": True, "schema_version": "task_list_result.v0.1",
        "items": [{
            **{key: task.get(key) for key in ("id", "title", "status", "updated_at")},
            "review_url": _review_url(args.web_base, task.get("review_path"), task["id"]),
        } for task in payload["items"]],
        "page": payload["page"], "total": payload["total"],
        "total_pages": payload["total_pages"],
        "next_action": "select_existing_task" if payload["items"] else "no_matching_tasks",
    }


def _task_context(args: argparse.Namespace) -> dict[str, Any]:
    payload = _request_json(
        "GET",
        f"{args.api_base.rstrip('/')}/article-tasks/{args.task_id}/editorial-brief/context",
        timeout=30,
    )
    context = payload.get("context")
    if not isinstance(context, dict):
        raise CliError("invalid_service_response", "规划上下文响应缺少 context", exit_code=3)
    return {
        "ok": True,
        "schema_version": "task_planner_context_result.v0.1",
        "task_id": payload.get("task_id", args.task_id),
        "expected_task_version": payload.get("expected_task_version"),
        "context": context,
        "next_action": "write_editorial_brief",
    }


def _upload_source(args: argparse.Namespace, slot: dict[str, Any], value: str, version: int) -> str:
    # Only explicit CLI arguments are files. Never resolve an article's src, even relative to the manuscript.
    path = Path(value)
    suffix = path.suffix.lower()
    if value.replace("\\", "/").startswith("//") or "://" in value or suffix not in SOURCE_MIME_TYPES:
        raise CliError("invalid_source_file", "请提供本地 PNG、JPEG、WebP 或 GIF 文件。")
    try:
        if not path.is_file():
            raise FileNotFoundError
        with path.open("rb") as stream:
            content = stream.read(10 * 1024 * 1024 + 1)
    except OSError as exc:
        raise CliError("invalid_source_file", "原图不存在或无法读取。") from exc
    if len(content) > 10 * 1024 * 1024:
        raise CliError("image_too_large", "单张图片不能超过 10MB。")
    fields = {"block_id": slot["block_id"], "source_binding": args.source_binding,
              "expected_task_version": str(version)}
    body, boundary = _multipart_image(fields, "source" + suffix, content)
    try:
        receipt = _request_json(
            "POST", f"{args.api_base.rstrip('/')}/article-tasks/{args.task_id}"
            f"/preflight/findings/{slot['finding_code']}/replace-asset",
            body=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=30,
        )
    except (OSError, HTTPException) as exc:
        raise CliError("service_unavailable", "未收到完整的原图回执。") from exc
    same = receipt.get("asset_id") == slot.get("asset_id")
    if (receipt.get("task_id") != args.task_id or receipt.get("block_id") != slot["block_id"]
            or not receipt.get("asset_id") or receipt.get("sha256") != hashlib.sha256(content).hexdigest()
            or receipt.get("version") != version + (0 if same else 1)):
        raise CliError("invalid_service_response", "原图回执与本次操作不符。")
    return "unchanged" if same else "replaced" if slot.get("asset_id") else "imported"


def _import_sources(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    current = _task_context(args)
    context = current["context"]
    version = args.expected_task_version
    slots = context.get("source_images")
    if not isinstance(slots, list) or not all(
        isinstance(s, dict) and isinstance(s.get("block_id"), str)
        and s.get("finding_code") in ("source_image_requires_import", "placeholder_image") for s in slots
    ):
        raise CliError("core_workflow_mismatch", "当前服务缺少原图清单，请核对工作台版本。", exit_code=3)
    if (current["task_id"] != args.task_id or current["expected_task_version"] != version
            or not args.source_binding or context.get("source_binding") != args.source_binding):
        raise CliError("version_conflict", "任务或原稿已变化，请重新读取 task context 并核对图位。", exit_code=5)
    supplied = dict(args.source)
    known = {s["block_id"] for s in slots}
    if len(supplied) != len(args.source) or len(known) != len(slots) or not supplied.keys() <= known:
        raise CliError("invalid_source_mapping", "图位重复或不属于当前原稿，未导入任何图片。", exit_code=5)

    items = []
    refresh = False
    for slot in slots:
        block_id = slot["block_id"]
        item = {"block_id": block_id}
        if block_id not in supplied:
            item["status"] = "already_present" if slot.get("asset_id") else "missing"
        elif refresh:
            item.update(status="failed", code="not_attempted", message="请先重新核对任务。")
        else:
            try:
                item["status"] = _upload_source(args, slot, supplied[block_id], version)
                if item["status"] != "unchanged":
                    version += 1
            except CliError as exc:
                # Continue only after definite per-file failures, never after an uncertain write.
                refresh = exc.code not in {"invalid_source_file", "empty_image", "image_too_large",
                                           "image_too_small", "invalid_image", "unsupported_image_type"}
                item.update(status="failed", code=exc.code,
                            message="请重新读取 task context 并核对原图。" if refresh else exc.message)
        items.append(item)
    statuses = [item["status"] for item in items]
    summary = {key: statuses.count(key) for key in ("failed", "missing", "unchanged", "already_present")}
    summary.update(discovered=len(items), succeeded=len(supplied) - summary["failed"])
    ok = not (summary["missing"] or summary["failed"])
    result = {
        "ok": ok, "schema_version": "task_source_import_result.v0.1", "task_id": args.task_id,
        "expected_task_version": version, "items": items, "summary": summary,
        "next_action": "refresh_context" if refresh else "continue_task" if ok else "verify_source_images",
    }
    if not ok:
        message = "已停止导入，请重新核对任务。" if refresh else "仍有原图待处理，请按图位补传。"
        result["error"] = {"code": "source_import_incomplete", "message": message, "retryable": False}
    return result, 0 if ok else 5


def _load_editorial_brief(path_value: str, *, label: str = "EditorialBrief") -> tuple[Path, dict[str, Any]]:
    path = Path(path_value).expanduser().resolve()
    if not path.is_file():
        raise CliError(
            "brief_file_not_found",
            f"找不到 {label} JSON 文件",
            exit_code=2,
            details={"path": str(path)},
        )
    if path.stat().st_size > 256 * 1024:
        raise CliError("brief_file_too_large", f"{label} JSON 不能超过 256KB", exit_code=2)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise CliError("invalid_brief_encoding", f"{label} 必须使用 UTF-8 编码", exit_code=2) from exc
    except json.JSONDecodeError as exc:
        raise CliError(
            "invalid_brief_json",
            f"{label} 文件不是合法 JSON",
            exit_code=2,
            details={"line": exc.lineno, "column": exc.colno},
        ) from exc
    if not isinstance(raw, dict):
        raise CliError("invalid_brief_json", f"{label} 顶层必须是 JSON 对象", exit_code=2)
    return path, raw


def _plan_task(args: argparse.Namespace) -> dict[str, Any]:
    try:
        _, brief = _load_editorial_brief(args.brief)
    except CliError as exc:
        exc.details.update(task_id=args.task_id, expected_task_version=args.expected_task_version,
                           next_action="revise_editorial_brief")
        raise
    if args.no_start:
        _check_task_service(args.api_base)
    else:
        _ensure_services(args.api_base, args.web_base, timeout=args.start_timeout)
    generation_body = json.dumps(
        {
            "mode": "start",
            "expected_task_version": args.expected_task_version,
            "planner": "host_agent",
            "editorial_brief": brief,
            "host_model": args.host_model,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    generation = _request_json(
        "POST",
        f"{args.api_base.rstrip('/')}/article-tasks/{args.task_id}/generate-plans",
        body=generation_body,
        headers={"Content-Type": "application/json"},
        timeout=args.plan_timeout,
    )
    metadata = (
        generation.get("planner_metadata")
        if isinstance(generation.get("planner_metadata"), dict)
        else {}
    )
    review_url = _review_url(args.web_base, generation.get("review_path"), args.task_id)
    if not review_url or generation.get("status") not in {"plans_ready", "plan_selected"}:
        raise CliError("plan_not_committed", "服务未确认 Agent 成稿已保存，请检查任务状态。", exit_code=5)
    if metadata.get("provider") != "host_agent" or metadata.get("fallback_used") is not False:
        raise CliError("unexpected_planner", "服务未按宿主规划交稿，请核对工作台版本。", exit_code=5)
    opened = bool(webbrowser.open(review_url, new=2)) if args.open else False
    return {
        "ok": True,
        "schema_version": "task_plan_result.v0.2",
        "task_id": args.task_id,
        "status": generation["status"],
        "planner": "host_agent",
        "planner_provider": metadata.get("provider"),
        "fallback_used": metadata["fallback_used"],
        "planner_model": metadata.get("model"),
        "normalization_count": int(metadata.get("normalization_count") or 0),
        "normalization_adjustments": metadata.get("normalization_adjustments") or [],
        **({"accepted_decisions": generation["accepted_decisions"]} if "accepted_decisions" in generation else {}),
        "review_url": review_url,
        "opened": opened,
        "next_action": "human_review",
        "command_completed": True,
        "background_service": True,
    }


def _image_context(args: argparse.Namespace) -> dict[str, Any]:
    if not args.no_start:
        _ensure_services(args.api_base, args.web_base, timeout=args.start_timeout)
    detail = _request_json(
        "GET",
        f"{args.api_base.rstrip('/')}/article-tasks/{args.task_id}",
        timeout=15,
    )
    task = detail.get("task") if isinstance(detail.get("task"), dict) else {}
    plan_id = str(task.get("selected_plan_id") or "")
    if not plan_id:
        raise CliError(
            "image_plan_not_selected",
            "任务还没有选定可处理图片的视觉方案",
            exit_code=5,
            details={"task_id": args.task_id},
        )
    context = _request_json(
        "GET",
        (
            f"{args.api_base.rstrip('/')}/article-tasks/{args.task_id}/plans/{plan_id}"
            f"/host-image-context?asset_type={args.asset_type}"
        ),
        timeout=30,
    )
    requests = context.get("requests") if isinstance(context.get("requests"), list) else []
    blocked = context.get("blocked_targets") or []
    revision = context.get("plan_revision")
    next_action = "generate_images_with_host" if requests else "host_image_handoff_blocked"
    recovery = None
    if (
        args.asset_type in {"cover", "all"} and type(revision) is int and revision >= 1
        and any(isinstance(t, dict) and t.get("asset_type") == "cover"
                and t.get("reason") == "cover_source_changed" for t in blocked)
    ):
        # A stale citation can be repaired, but it is never a generation request.
        # Keep every follow-up pinned to this service (important for parallel installations).
        connection = ["--api-base", args.api_base, "--web-base", args.web_base, "--json"]
        recovery = {
            "next_action": "revise_cover_from_saved_article",
            "instruction": "只读取已保存的正文，不重新排稿。用连续原句及所在 block_id 写入 source_refs，用 scene 描述无字画面。"
                           "将构思存为 UTF-8 JSON，替换 <concept.json>；提交成功后重新取封面请求，只用新请求生图。",
            "read_article_args": ["task", "context", args.task_id, *connection],
            "revise_cover_args": ["image", "revise-cover", args.task_id, "--plan-id", plan_id,
                                  "--expected-plan-revision", str(revision), "--file", "<concept.json>", "--no-start", *connection],
            "refresh_cover_args": ["image", "context", args.task_id, "--asset-type", "cover", "--no-start", *connection],
        }
        if not requests:
            next_action = recovery["next_action"]
    return {
        "ok": True,
        "schema_version": "host_image_context_result.v0.2",
        "task_id": args.task_id,
        "plan_id": plan_id,
        "requested_asset_type": context.get("requested_asset_type") or args.asset_type,
        "visual_system": context.get("visual_system"),
        "plan_revision": revision,
        "prompt_version": context.get("prompt_version"),
        "requests": requests,
        "blocked_targets": blocked,
        "output_rules": context.get("output_rules") or [],
        "request_count": len(requests),
        "next_action": next_action,
        **({"cover_recovery": recovery} if recovery else {}),
        "review_url": f"{args.web_base.rstrip('/')}/tasks/{args.task_id}",
    }


def _revise_cover_concept(args: argparse.Namespace) -> dict[str, Any]:
    _, concept = _load_editorial_brief(args.file, label="封面构思")
    if not args.no_start:
        _ensure_services(args.api_base, args.web_base, timeout=args.start_timeout)
    result = _request_json(
        "PATCH", f"{args.api_base.rstrip('/')}/article-tasks/{args.task_id}/plans/{args.plan_id}/cover-concept",
        body=json.dumps({"expected_plan_revision": args.expected_plan_revision, "cover_concept": concept},
                        ensure_ascii=False).encode("utf-8"), headers={"Content-Type": "application/json"},
    )
    return {"ok": True, **result, "images_generated": False}


def _image_import(args: argparse.Namespace) -> dict[str, Any]:
    if not args.no_start:
        _ensure_services(args.api_base, args.web_base, timeout=args.start_timeout)
    image_path = Path(args.file).expanduser().resolve()
    if not image_path.is_file():
        raise CliError(
            "image_file_not_found",
            "找不到宿主 Agent 生成的图片文件",
            exit_code=2,
            details={"path": str(image_path)},
        )
    if image_path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise CliError("unsupported_image_type", "只支持 PNG、JPEG 和 WEBP", exit_code=2)
    if image_path.stat().st_size > 8 * 1024 * 1024:
        raise CliError("image_too_large", "宿主 Agent 生成的图片不能超过 8MB", exit_code=2)
    if args.asset_type == "body_image" and not args.image_slot_id:
        raise CliError("image_slot_required", "正文配图导入必须提供 --slot-id", exit_code=2)
    if args.asset_type == "body_image" and args.expected_image_revision is None:
        raise CliError(
            "image_revision_required",
            "正文配图导入必须提供 --expected-image-revision",
            exit_code=2,
        )
    if args.asset_type == "cover" and args.expected_cover_candidate_count is None:
        raise CliError(
            "cover_revision_required",
            "封面导入必须提供 --expected-cover-candidate-count",
            exit_code=2,
        )
    body, boundary = _multipart_image_import(
        image_path,
        request_id=args.request_id,
        expected_plan_revision=args.expected_plan_revision,
        expected_image_revision=args.expected_image_revision,
        expected_cover_candidate_count=args.expected_cover_candidate_count,
        host_name=args.host_name,
        host_model=args.host_model,
    )
    if args.asset_type == "cover":
        endpoint = (
            f"{args.api_base.rstrip('/')}/article-tasks/{args.task_id}/plans/{args.plan_id}"
            "/cover-candidates/host-import"
        )
    else:
        endpoint = (
            f"{args.api_base.rstrip('/')}/article-tasks/{args.task_id}/plans/{args.plan_id}"
            f"/image-slots/{args.image_slot_id}/host-import"
        )
    payload = _request_json(
        "POST",
        endpoint,
        body=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        timeout=45,
    )
    state = payload.get("image_slot") if isinstance(payload.get("image_slot"), dict) else {}
    workspace = payload.get("workspace") if isinstance(payload.get("workspace"), dict) else {}
    return {
        "ok": True,
        "schema_version": "host_image_import_result.v0.2",
        "task_id": args.task_id,
        "plan_id": args.plan_id,
        "asset_type": args.asset_type,
        "image_slot_id": args.image_slot_id,
        "request_id": args.request_id,
        "candidate_count": (
            len(workspace.get("candidates") or [])
            if args.asset_type == "cover"
            else len(state.get("candidates") or [])
        ),
        "image_revision": state.get("image_revision"),
        "theme_compatibility": payload.get("theme_compatibility"),
        "review_notice": payload.get("review_notice"),
        "review_url": f"{args.web_base.rstrip('/')}/tasks/{args.task_id}",
        "next_action": "human_review",
    }


def _task_status(args: argparse.Namespace) -> dict[str, Any]:
    payload = _request_json(
        "GET", f"{args.api_base.rstrip('/')}/article-tasks/{args.task_id}", timeout=10
    )
    task = payload.get("task") if isinstance(payload.get("task"), dict) else {}
    summary = payload.get("input_summary") if isinstance(payload.get("input_summary"), dict) else {}
    preflight = summary.get("preflight_report") if isinstance(summary.get("preflight_report"), dict) else {}
    status = str(task.get("status") or "unknown")
    review_url = _review_url(args.web_base, payload.get("review_path"), args.task_id)
    handoff = task_handoff(task, reviewable=bool(review_url), planning_allowed=bool(preflight.get("planning_allowed")))
    return {
        "ok": True,
        "schema_version": "task_status_result.v0.1",
        "task_id": task.get("id", args.task_id),
        "status": status,
        "preflight_status": preflight.get("status"),
        "available_actions": payload.get("available_actions", []),
        "next_action": handoff.next_action,
        "review_url": review_url,
        "last_error": payload.get("last_error"),
    }


def _theme_pack_service(args: argparse.Namespace) -> str:
    try:
        base, _ = validate_address(args.api_base, None)
    except ValueError as exc:
        raise CliError("local_operator_required", "主题扩展包只能在本机工作台操作。", exit_code=2) from exc
    if not args.no_start:
        _ensure_services(args.api_base, args.web_base, timeout=args.start_timeout)
    return f"{base}/theme-packs"


def _theme_pack_post(args: argparse.Namespace, suffix: str, body: bytes, content_type: str) -> dict[str, Any]:
    url = _theme_pack_service(args)
    try:
        return _request_json(
            "POST", f"{url}/{suffix}", body=body, timeout=20, local_only=True,
            headers={"Content-Type": content_type, "X-Local-Intent": "local-operator"},
        )
    except (CliError, HTTPException, OSError) as exc:
        if isinstance(exc, CliError) and exc.code in {"http_404", "http_405"}:
            # Never fall back to POST /theme-packs: old servers silently overwrite.
            raise CliError("theme_pack_upgrade_required", "此工作台不支持安全导入或撤销，请更新并重启本机服务。",
                           exit_code=3) from exc
        if isinstance(exc, CliError) and exc.code == "theme_pack_conflict":
            raise CliError(
                exc.code, "同标识的主题内容不同，未写入。请先向作者说明差异并确认：取消、另存为新主题或替换当前主题。"
                "替换不改已有稿件，仅可撤销最近一次替换。确认后才可用 --action save_as 或 replace，"
                "并通过 --expected-conflict 提供 --json 返回的 error.details.conflict.token。", exit_code=5, details=exc.details,
            ) from exc
        if isinstance(exc, CliError) and (suffix == "validate" or not exc.retryable):
            raise
        if suffix == "validate":
            raise CliError("service_unavailable", "无法连接本机工作台校验主题。", exit_code=3, retryable=True) from exc
        raise CliError("theme_pack_result_unknown", "未能确认操作结果。请先用 theme list 核对，不要自动重试。",
                       exit_code=3) from exc


def _theme_pack_submit(args: argparse.Namespace, *, install: bool) -> dict[str, Any]:
    path = Path(args.file).expanduser().resolve()
    if not path.is_file():
        raise CliError("theme_pack_file_missing", f"主题扩展包不存在：{path}", exit_code=2)
    fields = {}
    if install and (args.action or args.expected_conflict):
        if (len(args.action) != 1 or len(args.expected_conflict) != 1
                or not re.fullmatch("[a-f0-9]{64}", args.expected_conflict[0])):
            raise CliError("theme_pack_confirmation_required", "请先让作者确认本次冲突处理方式，再提供对应的一组操作和确认码。",
                           exit_code=2)
        fields = {"action": args.action[0], "expected_conflict": args.expected_conflict[0]}
    body, boundary = _multipart_theme_pack(path, fields)
    payload = _theme_pack_post(args, "install" if install else "validate", body, f"multipart/form-data; boundary={boundary}")
    manifest = payload.get("manifest") if isinstance(payload.get("manifest"), dict) else {}
    theme_id = str(manifest.get("id") or "")
    report = payload.get("delivery_report") or {}
    if report.get("local_delivery") == "blocking" or report.get("rehearsal", {}).get("status") == "blocking":
        # Older servers may return HTTP 200 even when delivery is blocked.
        raise CliError("theme_pack_delivery_blocked", "主题交付检查存在阻断，请修复后重试。",
                       details={"delivery_report": report, "server_reported_installed": bool(payload.get("installed"))})
    if not theme_id or (install and payload.get("installed") is not True) or (not install and payload.get("valid") is not True):
        raise CliError("theme_pack_result_invalid", "主题接口未确认校验或安装成功，请检查结果后重试。")
    result = {
        "ok": True,
        "schema_version": "theme_pack_install_result.v0.1" if install else "theme_pack_validation_result.v0.1",
        "delivery_report": payload.get("delivery_report"),
        "next_action": (payload.get("delivery_report") or {}).get("next_action"),
        "valid": True,
        "installed": bool(install),
        "manifest": manifest,
        "theme_id": theme_id,
    }
    if install:
        outcome = payload.get("outcome")
        allowed = {None: ("installed", "unchanged"), "save_as": ("saved_as", "unchanged"), "replace": ("replaced",)}
        undo_token = payload.get("undo_token")
        if (outcome not in allowed[fields.get("action")] or (outcome == "replaced" and not undo_token)
                or (undo_token is not None and not re.fullmatch("[a-f0-9]{64}", str(undo_token)))):
            raise CliError("theme_pack_result_invalid", "未能确认安装结果。请先用 theme list 核对，不要自动重试。")
        result["outcome"] = outcome
        if undo_token:
            result["undo_token"] = undo_token
        result["gallery_url"] = f"{args.web_base.rstrip('/')}/theme-gallery/{theme_id}"
        if args.open:
            result["opened"] = bool(webbrowser.open(str(result["gallery_url"]), new=2))
    return result


def _theme_pack_undo(args: argparse.Namespace) -> dict[str, Any]:
    from .theme_packs import THEME_PACK_ID_RE

    if (len(args.theme_id) != 1 or not THEME_PACK_ID_RE.fullmatch(args.theme_id[0])
            or len(args.expected_undo) != 1 or not re.fullmatch("[a-f0-9]{64}", args.expected_undo[0])):
        raise CliError("theme_pack_confirmation_required", "请先让作者确认恢复上次替换前的主题，再提供对应的主题标识和撤销码。",
                       exit_code=2)
    theme_id = args.theme_id[0]
    result = _theme_pack_post(args, f"{theme_id}/undo-replace",
                              json.dumps({"expected_undo": args.expected_undo[0]}).encode(), "application/json")
    if (result.get("outcome") != "restored" or not isinstance(result.get("manifest"), dict)
            or result["manifest"].get("id") != theme_id):
        raise CliError("theme_pack_result_invalid", "未能确认撤销结果。请先用 theme list 核对，不要自动重试。")
    return {
        "ok": True, "schema_version": "theme_pack_undo_result.v0.1", "theme_id": theme_id,
        "outcome": result["outcome"], "manifest": result["manifest"], "delivery_report": result.get("delivery_report"),
        "gallery_url": f"{args.web_base.rstrip('/')}/theme-gallery/{theme_id}",
    }


def _theme_pack_list(args: argparse.Namespace) -> dict[str, Any]:
    payload = _request_json("GET", _theme_pack_service(args), headers={"X-Local-Intent": "local-operator"}, local_only=True)
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    return {
        "ok": True,
        "schema_version": "theme_pack_list_result.v0.1",
        "count": len(items),
        "items": items,
        "undo_tokens": payload.get("undo_tokens", {}),
        "gallery_url": f"{args.web_base.rstrip('/')}/theme-gallery",
    }


def _emit(payload: dict[str, Any], *, json_output: bool) -> None:
    if json_output:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        return
    if payload.get("ok"):
        for key, value in payload.items():
            if key not in {"ok", "schema_version"}:
                print(f"{key}: {value}")
    else:
        error = payload.get("error", {})
        print(f"错误 [{error.get('code', 'unknown')}]: {error.get('message', '')}", file=sys.stderr)


def _add_connection_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--api-base")
    parser.add_argument("--web-base")


class _DirectorParser(argparse.ArgumentParser):
    def parse_args(self, args=None, namespace=None):
        result = super().parse_args(args, namespace)
        if hasattr(result, "api_base"):
            result.api_base, result.web_base = _connection_address(result.api_base, result.web_base)
        return result


def build_parser() -> argparse.ArgumentParser:
    parser = _DirectorParser(prog="visual-director", description="公众号视觉主编本地 CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser("doctor", help="检查本地运行状态")
    _add_connection_args(doctor)
    doctor.add_argument("--json", action="store_true", dest="json_output")

    serve = subparsers.add_parser("serve", help="启动本地 API 与工作台")
    _add_connection_args(serve)
    serve.add_argument("--detach", action="store_true", default=True)
    serve.add_argument("--start-timeout", type=float, default=45)
    serve.add_argument("--json", action="store_true", dest="json_output")

    stop = subparsers.add_parser("stop", help="Stop services started by this CLI")
    stop.add_argument("--json", action="store_true", dest="json_output")

    network = subparsers.add_parser("network", help="本机网络辅助工具")
    network_subparsers = network.add_subparsers(dest="network_command", required=True)
    public_ip = network_subparsers.add_parser("public-ip", help="显式查询当前公网出口 IP")
    public_ip.add_argument("--json", action="store_true", dest="json_output")

    data = subparsers.add_parser("data", help="盘点本机历史、清理未完成稿和重复备份或恢复数据")
    data_subparsers = data.add_subparsers(dest="data_command", required=True)
    data_scan = data_subparsers.add_parser("scan", help="只读扫描已知或显式指定的数据目录")
    data_scan.add_argument("--candidate", action="append", default=[], help="额外候选数据目录，可重复")
    data_scan.add_argument("--json", action="store_true", dest="json_output")
    backups = data_subparsers.add_parser("backups", help="离线核验本机备份并预览重复副本，不删除或恢复数据")
    backups.add_argument("--locate", metavar="BACKUP_ID", help="只核验指定备份，通过后返回其本地路径")
    backups.add_argument("--json", action="store_true", dest="json_output")
    cleanup = data_subparsers.add_parser("cleanup-backups", help="仅清理用户确认过的重复备份", allow_abbrev=False)
    cleanup.add_argument("--preview-token", action="append", default=[], help="本次 data backups 预览中的 cleanup_token")
    cleanup.add_argument("--yes", action="store_true", help="用户已确认清理本次预览中的重复备份")
    cleanup.add_argument("--json", action="store_true", dest="json_output")
    unfinished = data_subparsers.add_parser("unfinished", help="在已启动的本机工作台只读查询可清理的未完成稿")
    unfinished.add_argument("--json", action="store_true", dest="json_output")
    remove = data_subparsers.add_parser("cleanup-unfinished", help="仅清理用户确认过的未完成稿", allow_abbrev=False)
    remove.add_argument("--preview-token", action="append", default=[], help="本次 data unfinished 的 cleanup_token")
    remove.add_argument("--task-id", action="append", default=[], help="用户选中的稿件 ID，可重复指定，最多 100 篇")
    remove.add_argument("--yes", action="store_true", help="用户已明确确认清理所选未完成稿")
    remove.add_argument("--json", action="store_true", dest="json_output")
    data_recover = data_subparsers.add_parser("recover", help="备份目标后恢复一个完整历史数据集")
    _add_connection_args(data_recover)
    data_recover.add_argument("--from", required=True, dest="source", help="来源数据目录")
    data_recover.add_argument("--activate", action="store_true", help="目标已有任务时显式激活来源数据")
    data_recover.add_argument("--yes", action="store_true", help="确认执行非空目标切换")
    data_recover.add_argument("--json", action="store_true", dest="json_output")

    image = subparsers.add_parser("image", help="与宿主 Agent 交换受控配图请求和候选文件")
    image_subparsers = image.add_subparsers(dest="image_command", required=True)
    image_context = image_subparsers.add_parser("context", help="读取当前主题的宿主生图请求")
    _add_connection_args(image_context)
    image_context.add_argument("task_id")
    image_context.add_argument(
        "--asset-type",
        choices=["body_image", "cover", "all"],
        default="body_image",
        help="读取正文配图、封面或全部宿主生图请求",
    )
    image_context.add_argument("--no-start", action="store_true")
    image_context.add_argument("--start-timeout", type=float, default=45)
    image_context.add_argument("--json", action="store_true", dest="json_output")

    revise_cover = image_subparsers.add_parser("revise-cover", help="只调整封面构思，不生图或替换当前封面")
    _add_connection_args(revise_cover)
    revise_cover.add_argument("task_id")
    revise_cover.add_argument("--plan-id", required=True)
    revise_cover.add_argument("--expected-plan-revision", type=int, required=True)
    revise_cover.add_argument("--file", required=True, help="UTF-8 JSON：scene 和 source_refs")
    revise_cover.add_argument("--no-start", action="store_true")
    revise_cover.add_argument("--start-timeout", type=float, default=45)
    revise_cover.add_argument("--json", action="store_true", dest="json_output")

    image_import = image_subparsers.add_parser("import", help="导入宿主 Agent 生成的图片候选")
    _add_connection_args(image_import)
    image_import.add_argument("task_id")
    image_import.add_argument("--plan-id", required=True)
    image_import.add_argument(
        "--asset-type",
        choices=["body_image", "cover"],
        default="body_image",
    )
    image_import.add_argument("--slot-id", dest="image_slot_id")
    image_import.add_argument("--request-id", required=True)
    image_import.add_argument("--expected-plan-revision", required=True, type=int)
    image_import.add_argument("--expected-image-revision", type=int)
    image_import.add_argument("--expected-cover-candidate-count", type=int)
    image_import.add_argument("--file", required=True)
    image_import.add_argument("--host-name", default="host_agent")
    image_import.add_argument("--host-model", default="host_managed")
    image_import.add_argument("--no-start", action="store_true")
    image_import.add_argument("--start-timeout", type=float, default=45)
    image_import.add_argument("--json", action="store_true", dest="json_output")

    theme = subparsers.add_parser("theme", help="校验、安装和查看本机主题扩展包")
    theme_subparsers = theme.add_subparsers(dest="theme_command", required=True)
    theme_review = theme_subparsers.add_parser("review", help="离线生成逐角色长短文案与图片自检材料，不安装主题")
    theme_review.add_argument("--file", required=True)
    theme_review.add_argument("--output", required=True)
    theme_review.add_argument("--image", required=True, help="可安全使用的本地 PNG/JPEG/WebP 测试图片")
    theme_review.add_argument("--reference-image", action="append", default=[], help="可重复指定参考截图")
    theme_review.add_argument("--json", action="store_true", dest="json_output")
    for command_name, command_help in (
        ("validate", "只校验主题扩展包，不写入本机主题库"),
        ("install", "校验并安装主题扩展包"),
    ):
        command = theme_subparsers.add_parser(command_name, help=command_help, allow_abbrev=False)
        _add_connection_args(command)
        command.add_argument("--file", required=True)
        command.add_argument("--no-start", action="store_true")
        command.add_argument("--start-timeout", type=float, default=45)
        if command_name == "install":
            command.add_argument("--open", action="store_true")
            command.add_argument("--action", action="append", default=[], choices=["save_as", "replace"],
                                 help="仅在作者明确同意后另存或替换同标识主题")
            command.add_argument("--expected-conflict", action="append", default=[], help="本次冲突的 conflict.token")
        command.add_argument("--json", action="store_true", dest="json_output")
    undo = theme_subparsers.add_parser("undo-replace", help="作者确认后恢复上次替换前的本机主题", allow_abbrev=False)
    _add_connection_args(undo)
    undo.add_argument("--theme-id", action="append", required=True)
    undo.add_argument("--expected-undo", action="append", required=True, help="本次替换返回的 undo_token")
    undo.add_argument("--no-start", action="store_true")
    undo.add_argument("--start-timeout", type=float, default=45)
    undo.add_argument("--json", action="store_true", dest="json_output")
    theme_list = theme_subparsers.add_parser("list", help="列出已安装的本机主题扩展包")
    _add_connection_args(theme_list)
    theme_list.add_argument("--no-start", action="store_true")
    theme_list.add_argument("--start-timeout", type=float, default=45)
    theme_list.add_argument("--json", action="store_true", dest="json_output")

    task = subparsers.add_parser("task", help="管理视觉任务")
    task_subparsers = task.add_subparsers(dest="task_command", required=True)

    create = task_subparsers.add_parser("create", help="从 Markdown 创建任务")
    _add_connection_args(create)
    create.add_argument("--file", required=True)
    create.add_argument(
        "--article-type",
        choices=["data_policy", "viewpoint_trend", "tutorial_steps", "lively_growth"],
    )
    create.add_argument("--account-id", default="default")
    create.add_argument(
        "--allow-light-edits", action="store_true",
        help="允许宿主在已有稿首次规划时另附可恢复的普通正文改句；不改导入文件",
    )
    create.add_argument("--idempotency-key")
    create.add_argument("--new-task", action="store_true", help="Create another task even if the input is unchanged")
    create.add_argument("--open", action="store_true", help="仅在复用已有成稿时打开工作台")
    create.add_argument("--no-start", action="store_true")
    create.add_argument("--start-timeout", type=float, default=45)
    create.add_argument("--json", action="store_true", dest="json_output")

    task_list = task_subparsers.add_parser("list", help="按标题查找已有任务，不读取文章正文")
    _add_connection_args(task_list)
    task_list.add_argument("--query", default="")
    task_list.add_argument("--include-unplanned", action="store_true", help="同时查找尚未成稿的任务，以便 Agent 继续规划")
    task_list.add_argument("--page", type=int, default=1)
    task_list.add_argument("--page-size", type=int, default=8)
    task_list.add_argument("--json", action="store_true", dest="json_output")

    status = task_subparsers.add_parser("status", help="查看任务状态")
    _add_connection_args(status)
    status.add_argument("task_id")
    status.add_argument("--json", action="store_true", dest="json_output")

    context = task_subparsers.add_parser("context", help="读取宿主 Agent 的安全规划上下文")
    _add_connection_args(context)
    context.add_argument("task_id")
    context.add_argument("--json", action="store_true", dest="json_output")

    sources = task_subparsers.add_parser("import-sources", help="按原稿图位批量导入明确提供的本地原图")
    _add_connection_args(sources)
    sources.add_argument("task_id")
    sources.add_argument("--source-binding", required=True)
    sources.add_argument("--expected-task-version", required=True, type=int)
    sources.add_argument("--source", nargs=2, action="append", metavar=("BLOCK_ID", "FILE"), required=True)
    sources.add_argument("--json", action="store_true", dest="json_output")

    plan = task_subparsers.add_parser("plan", help="使用宿主 Agent 生成的 EditorialBrief 生成方案")
    _add_connection_args(plan)
    plan.add_argument("task_id")
    plan.add_argument("--brief", required=True)
    plan.add_argument("--expected-task-version", required=True, type=int)
    plan.add_argument("--host-model", default="host_managed")
    plan.add_argument("--plan-timeout", type=float, default=120)
    plan.add_argument("--open", action="store_true")
    plan.add_argument("--no-start", action="store_true")
    plan.add_argument("--start-timeout", type=float, default=45)
    plan.add_argument("--json", action="store_true", dest="json_output")

    open_task = task_subparsers.add_parser("open", help="打开已有任务")
    _add_connection_args(open_task)
    open_task.add_argument("task_id")
    open_task.add_argument("--json", action="store_true", dest="json_output")

    return parser


def run(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = argparse.Namespace()
    try:
        parser.parse_args(argv, namespace=args)
        if args.command == "task" and args.task_command not in {"create", "plan"}:
            _check_task_service(args.api_base)
        if args.command == "doctor":
            payload, exit_code = _doctor(args.api_base, args.web_base)
        elif args.command == "serve":
            services = _ensure_services(args.api_base, args.web_base, timeout=args.start_timeout)
            payload = {
                "ok": True,
                "schema_version": "serve_result.v0.1",
                "api_base": args.api_base,
                "web_base": args.web_base,
                "started": services["started"],
                "reused": not bool(services["started"]),
                "background": True,
                "process_mode": "detached",
                "command_completed": True,
            }
            exit_code = 0
        elif args.command == "stop":
            payload, exit_code = _stop_services()
        elif args.command == "network" and args.network_command == "public-ip":
            payload, exit_code = _network_public_ip()
        elif args.command == "data" and args.data_command == "scan":
            payload, exit_code = _data_scan(args), 0
        elif args.command == "data" and args.data_command == "backups":
            payload, exit_code = _data_backups(args), 0
        elif args.command == "data" and args.data_command == "cleanup-backups":
            payload, exit_code = _cleanup_backups(args)
        elif args.command == "data" and args.data_command in {"unfinished", "cleanup-unfinished"}:
            payload, exit_code = _data_unfinished(args)
        elif args.command == "data" and args.data_command == "recover":
            payload, exit_code = _data_recover(args), 0
        elif args.command == "image" and args.image_command == "context":
            payload, exit_code = _image_context(args), 0
        elif args.command == "image" and args.image_command == "revise-cover":
            payload, exit_code = _revise_cover_concept(args), 0
        elif args.command == "image" and args.image_command == "import":
            payload, exit_code = _image_import(args), 0
        elif args.command == "theme" and args.theme_command == "validate":
            payload, exit_code = _theme_pack_submit(args, install=False), 0
        elif args.command == "theme" and args.theme_command == "review":
            from .theme_packs import ThemePackError
            from .theme_review import build_theme_review
            try:
                payload = build_theme_review(Path(args.file), Path(args.output), Path(args.image), [Path(p) for p in args.reference_image])
                if not payload.get("ok", False):
                    raise CliError("theme_production_check_failed", "主题试样已保存，但声明布局未通过正式渲染入口检查，请先修复接入。",
                                   details={"production_check": payload.get("production_check"), "review_file": payload.get("review_file")})
                exit_code = 0
            except ThemePackError as exc:
                raise CliError("theme_review_failed", str(exc), details={"field_errors": exc.field_errors}) from exc
            except (OSError, ValueError) as exc:
                raise CliError("theme_review_failed", str(exc)) from exc
        elif args.command == "theme" and args.theme_command == "install":
            payload, exit_code = _theme_pack_submit(args, install=True), 0
        elif args.command == "theme" and args.theme_command == "undo-replace":
            payload, exit_code = _theme_pack_undo(args), 0
        elif args.command == "theme" and args.theme_command == "list":
            payload, exit_code = _theme_pack_list(args), 0
        elif args.command == "task" and args.task_command == "create":
            payload, exit_code = _create_task(args), 0
        elif args.command == "task" and args.task_command == "list":
            payload, exit_code = _task_list(args), 0
        elif args.command == "task" and args.task_command == "status":
            payload, exit_code = _task_status(args), 0
        elif args.command == "task" and args.task_command == "context":
            payload, exit_code = _task_context(args), 0
        elif args.command == "task" and args.task_command == "import-sources":
            payload, exit_code = _import_sources(args)
        elif args.command == "task" and args.task_command == "plan":
            payload, exit_code = _plan_task(args), 0
        elif args.command == "task" and args.task_command == "open":
            state = _task_status(args)
            review_url = state["review_url"]
            if not review_url:
                raise CliError("plan_not_ready", "任务还没有可供审核的成稿。", exit_code=5,
                               details={"task_id": args.task_id, "next_action": state["next_action"]})
            opened = bool(webbrowser.open(review_url, new=2))
            payload = {
                "ok": True,
                "schema_version": "task_open_result.v0.1",
                "task_id": args.task_id,
                "review_url": review_url,
                "opened": opened,
            }
            exit_code = 0
        else:
            parser.error("未知命令")
            return 2
    except CliError as exc:
        payload, exit_code = exc.payload(), exc.exit_code
    _emit(payload, json_output=bool(getattr(args, "json_output", False)))
    return exit_code


def main() -> None:
    # GitHub-hosted Windows runners and some desktop Agents expose a redirected
    # cp1252 stdout even though the surrounding PowerShell process is UTF-8.
    # The CLI contract is JSON/UTF-8 on every platform.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="strict")
    raise SystemExit(run())


if __name__ == "__main__":
    main()
