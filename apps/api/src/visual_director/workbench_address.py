"""Local workbench origin shared by the installer and persistent CLI (stdlib only)."""
from __future__ import annotations

import json
import re
from pathlib import Path


DEFAULT_WEB_BASE = "http://127.0.0.1:8000"
DEFAULT_API_BASE = DEFAULT_WEB_BASE + "/api/v1"
_ORIGIN = re.compile(r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::([1-9][0-9]{0,4}))?")


def validate_address(api_base: str | None, web_base: str | None) -> tuple[str, str]:
    """The packaged UI and API are served by one process on one loopback port."""
    if api_base is None and web_base is None:
        return DEFAULT_API_BASE, DEFAULT_WEB_BASE
    if any(value is not None and not isinstance(value, str) for value in (api_base, web_base)):
        raise ValueError("Invalid workbench address")
    api = api_base.removesuffix("/") if api_base is not None else None
    web = web_base.removesuffix("/") if web_base is not None else (api or "").removesuffix("/api/v1")
    match = _ORIGIN.fullmatch(web)
    if not match or int(match[1] or 80) > 65535 or (api is not None and api != web + "/api/v1"):
        raise ValueError("Expected a single local workbench origin and its /api/v1 endpoint")
    return web + "/api/v1", web


def resolve_install_address(
    install_root: Path, api_base: str | None = None, web_base: str | None = None,
) -> tuple[str, str]:
    if api_base is not None or web_base is not None:
        return validate_address(api_base, web_base)

    # Shared Windows launchers supply their registered profile explicitly.
    # Older private installs only knew the address while a managed service ran.
    for path in (install_root / "install.json", install_root / "runtime" / "runtime.json"):
        if not path.is_file():
            continue
        record = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(record, dict):
            raise ValueError("Invalid installation record")
        if "api_base" in record or "web_base" in record:
            if not record.get("api_base") or not record.get("web_base"):
                raise ValueError("Incomplete workbench address")
            return validate_address(record["api_base"], record["web_base"])
    return DEFAULT_API_BASE, DEFAULT_WEB_BASE
