"""Passive release discovery. No installer, credential, or article data is involved."""
from __future__ import annotations

import json
import platform
import re
import threading
import time
from collections.abc import Callable
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .onboarding import _atomic_write_json

REPOSITORY = "zhouke0929/wechat-visual-director"
VERSION_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/main/VERSION"
VERSION_API_URL = f"https://api.github.com/repos/{REPOSITORY}/contents/VERSION?ref=main"
CHECK_INTERVAL = 7 * 24 * 60 * 60
RETRY_INTERVAL = 24 * 60 * 60
_CORE = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
_IDENTS = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
_VERSION = re.compile(_CORE + rf"(?:-({_IDENTS}))?(?:\+{_IDENTS})?")


def _key(value: object, *, stable: bool = False) -> tuple[int, int, int, bool] | None:
    if not isinstance(value, str) or len(value) > 64:
        return None
    match = _VERSION.fullmatch(value)
    if not match or (stable and (match[4] or "+" in value)):
        return None
    if match[4] and any(len(s) > 1 and s.startswith("0") and s.isdecimal() for s in match[4].split(".")):
        return None
    # Only remote stable vs. installed is compared; two prereleases never need ordering.
    return int(match[1]), int(match[2]), int(match[3]), match[4] is None


def release_target(system: str, machine: str) -> str | None:
    architecture = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine.lower())
    if system == "Windows" and architecture == "x64":
        return "windows-x64"
    if system == "Darwin" and architecture:
        return f"macos-{architecture}"
    return None


def _get(url: str, limit: int) -> bytes:
    headers = {"User-Agent": "wechat-visual-director-update-check"}
    if url == VERSION_API_URL:
        headers["Accept"] = "application/vnd.github.raw+json"
    req = Request(url, headers=headers)
    with urlopen(req, timeout=4) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("oversized release metadata")
    return data


def _version_bytes(get: Callable[[str, int], bytes]) -> bytes:
    try:
        return get(VERSION_URL, 256)
    except HTTPError as exc:
        # Do not retry a denial, a missing file or a rate limit via another host.
        if exc.code not in (408, 500, 502, 503, 504) or exc.headers.get("Retry-After"):
            raise
    except (OSError, HTTPException):
        pass
    # Another official host, but exactly the same file on the same branch.
    return get(VERSION_API_URL, 256)


def find_update(current: str, target: str, get: Callable[[str, int], bytes] = _get) -> str | None:
    candidate = _version_bytes(get).decode("utf-8-sig").strip()
    remote, local = _key(candidate, stable=True), _key(current)
    if remote is None or local is None or remote <= local:
        return None
    release = json.loads(get(f"https://api.github.com/repos/{REPOSITORY}/releases/tags/v{candidate}", 512 * 1024))
    if not isinstance(release, dict) or release.get("tag_name") != f"v{candidate}" or (
        release.get("draft") is not False or release.get("prerelease") is not False
    ):
        raise ValueError("not a published stable release")
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ValueError("invalid asset list")
    suffix = "zip" if target == "windows-x64" else "tar.gz"
    package = f"wechat-visual-director-{target}-v{candidate}.{suffix}"
    available = {
        item["name"] for item in assets if isinstance(item, dict) and isinstance(item.get("name"), str)
        and item.get("state") == "uploaded" and isinstance(item.get("size"), int) and item["size"] > 0
    }
    if not {package, package + ".sha256"} <= available:
        raise ValueError("release assets are not ready")
    return candidate


def _read(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            data = stream.read(8193)
        if len(data) > 8192:
            return {}
        raw = json.loads(data)
        return raw if isinstance(raw, dict) else {}
    except (ValueError, OSError, RecursionError):
        return {}


class SoftwareUpdate:
    def __init__(self, directory: Path, current: str, *, discover: Callable[[str, str], str | None] = find_update,
                 target: str | None = None, clock: Callable[[], float] = time.time) -> None:
        self.current = current
        self.target = target or release_target(platform.system(), platform.machine())
        self.discover = discover
        self.clock = clock
        self.lock = threading.Lock()
        self.cache_path = directory / "software-update-cache.json"
        # Separate files: a metadata refresh cannot overwrite the user's dismissal.
        self.preference_path = directory / "software-update-preferences.json"
        self.memory_cache: dict[str, Any] = {}

    def _cache(self) -> dict[str, Any]:
        state = self.memory_cache or _read(self.cache_path)
        return state if (state.get("current"), state.get("target")) == (self.current, self.target) else {}

    def _ignored(self) -> set[str]:
        entries = _read(self.preference_path).get("ignored_versions")
        return {v for v in entries if _key(v, stable=True)} if isinstance(entries, list) else set()

    def _result(self, candidate: Any = None) -> dict[str, Any]:
        remote, local = _key(candidate, stable=True), _key(self.current)
        offer = None
        if remote and local and remote > local and candidate not in self._ignored():
            offer = {"version": candidate, "release_url": f"https://github.com/{REPOSITORY}/releases/tag/v{candidate}"}
        return {"current_version": self.current, "update": offer}

    def status(self) -> dict[str, Any]:
        if not self.target or not _key(self.current):
            return self._result()
        with self.lock:
            state = self._cache()
            now = self.clock()
            until = state.get("next_check")
            if isinstance(until, (float, int)) and now < until <= now + CHECK_INTERVAL:
                return self._result(state.get("candidate"))
            try:
                candidate = self.discover(self.current, self.target)
                interval = CHECK_INTERVAL
            except (OSError, ValueError, HTTPException, RecursionError):
                candidate, interval = None, RETRY_INTERVAL
            state = {"current": self.current, "target": self.target, "candidate": candidate,
                     "next_check": self.clock() + interval}
            try:
                _atomic_write_json(self.cache_path, state)
            except OSError:
                self.memory_cache = state  # Read-only profiles still get an in-process throttle.
            else:
                self.memory_cache = {}
            return self._result(candidate)

    def ignore(self, version: str) -> dict[str, Any]:
        with self.lock:
            candidate = self._cache().get("candidate")
            if not _key(version, stable=True) or version != candidate:
                raise ValueError("version does not match the offered update")
            _atomic_write_json(self.preference_path, {"ignored_versions": sorted(self._ignored() | {version})})
            return self._result()
