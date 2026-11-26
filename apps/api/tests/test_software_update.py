import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient

from visual_director.main import create_app
from visual_director import software_update
from visual_director.software_update import (
    CHECK_INTERVAL, RETRY_INTERVAL, REPOSITORY, VERSION_URL, VERSION_API_URL,
    SoftwareUpdate, find_update, release_target,
)


def published(version, filename):
    return {"tag_name": f"v{version}", "draft": False, "prerelease": False, "assets": [
        {"name": name, "state": "uploaded", "size": size}
        for name, size in ((filename, 9000), (filename + ".sha256", 96))
    ]}


def test_contents_api_requests_raw_file_not_json(monkeypatch):
    def open_file(request, timeout):
        assert request.full_url == VERSION_API_URL
        assert request.get_header("Accept") == "application/vnd.github.raw+json"
        assert timeout == 4
        return BytesIO(b"1.1.0\n")
    monkeypatch.setattr(software_update, "urlopen", open_file)
    assert software_update._get(VERSION_API_URL, 256) == b"1.1.0\n"


@pytest.mark.parametrize("primary,backup,release,route,offered", [
    (TimeoutError(), b"1.1.0", "ready", "RAV", True),
    (HTTPError(VERSION_URL, 502, "gateway", {}, None), b"1.0.0", None, "RA", False),
    (OSError(), b"1.2.0-beta.1", None, "RA", False),
    (OSError(), OSError(), None, "RA", False),
    (OSError(), b"1.1.0", "missing-assets", "RAV", False),
    (b"1.1.0", None, HTTPError("release", 403, "rate limit", {}, None), "RV", False),
    (HTTPError(VERSION_URL, 429, "rate limit", {}, None), None, None, "R", False),
    (HTTPError(VERSION_URL, 503, "busy", {"Retry-After":"60"}, None), None, None, "R", False),
    (HTTPError(VERSION_URL, 404, "not found", {}, None), None, None, "R", False),
])
def test_optional_version_fallback(tmp_path, primary, backup, release, route, offered):
    calls = []
    def read(url, limit):
        if url == VERSION_URL:
            calls.append("R")
            value = primary
        elif url == VERSION_API_URL:
            calls.append("A")
            assert limit == 256
            value = backup
        else:
            assert url.endswith("/releases/tags/v1.1.0")
            calls.append("V")
            if isinstance(release, str):
                meta = published("1.1.0", "wechat-visual-director-windows-x64-v1.1.0.zip")
                if release == "missing-assets":
                    meta["assets"] = []
                return json.dumps(meta).encode()
            value = release
        if isinstance(value, Exception):
            raise value
        assert isinstance(value, bytes), "unexpected request"
        return value

    checker = SoftwareUpdate(tmp_path, "1.0.0", target="windows-x64",
                             discover=lambda v, t: find_update(v, t, read))
    result = checker.status()
    assert (result["update"] is not None) is offered
    assert checker.status() == result
    assert "".join(calls) == route


@pytest.mark.parametrize(("system", "machine", "expected", "suffix"), [
    ("Windows", "AMD64", "windows-x64", "zip"),
    ("Darwin", "aarch64", "macos-arm64", "tar.gz"),
    ("Darwin", "x86_64", "macos-x64", "tar.gz"),
])
def test_discovery_uses_installer_version_and_uploaded_platform_assets(system, machine, expected, suffix):
    latest = "1.10.0"
    target = release_target(system, machine)
    assert target == expected
    urls = []

    def read(url, limit):
        urls.append(url)
        if url == VERSION_URL:
            return (latest + "\n").encode()
        return json.dumps(published(latest, f"wechat-visual-director-{expected}-v{latest}.{suffix}")).encode()

    assert find_update("1.9.12", target, read) == latest
    assert urls == [VERSION_URL, f"https://api.github.com/repos/{REPOSITORY}/releases/tags/v1.10.0"]


@pytest.mark.parametrize(("current", "remote", "offered"), [
    ("1.1.0-alpha.31", "1.1.0", True), ("1.1.0+build.5", "1.1.0", False),
    ("1.1.1", "1.1.0", False), ("1.1.0", "1.2.0-beta.2", False),
    ("1.1.0", "1.2.0/asset", False), ("dev", "1.1.0", False),
])
def test_only_strictly_newer_stable(current, remote, offered):
    def read(url, limit):
        if url == VERSION_URL:
            return remote.encode()
        assert offered
        return json.dumps(published(remote, f"wechat-visual-director-windows-x64-v{remote}.zip")).encode()

    assert find_update(current, "windows-x64", read) == (remote if offered else None)


@pytest.mark.parametrize("bad", ["draft", "prerelease", "tag", "package", "checksum", "processing", "empty"])
def test_no_offer_when_release_not_installable(tmp_path, bad):
    release = published("1.1.0", "wechat-visual-director-windows-x64-v1.1.0.zip")
    if bad in {"draft", "prerelease"}:
        release[bad] = True
    elif bad == "tag":
        release["tag_name"] = "v1.1.1"
    elif bad in {"package", "checksum"}:
        release["assets"].pop(0 if bad == "package" else 1)
    elif bad == "processing":
        release["assets"][0]["state"] = "new"
    else:
        release["assets"][0]["size"] = 0
    read = lambda url, _: b"1.1.0" if url == VERSION_URL else json.dumps(release).encode()
    checker = SoftwareUpdate(tmp_path, "1.0.0", target="windows-x64", discover=lambda v, t: find_update(v, t, read))
    assert checker.status() == {"current_version": "1.0.0", "update": None}


def test_caching_concurrent_requests_restart_offline_and_ignore(tmp_path):
    now = [1000.]
    versions = iter(["1.1.0", OSError("offline"), "1.2.0"])
    calls = []
    def discover(current, target):
        calls.append(target)
        result = next(versions)
        if isinstance(result, Exception):
            raise result
        return result
    def create():
        return SoftwareUpdate(tmp_path, "1.0.0", target="macos-arm64", discover=discover, clock=lambda: now[0])
    checker = create()
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: checker.status(), range(16)))
    assert len(calls) == 1
    assert all(x["update"] == {"version": "1.1.0", "release_url": f"https://github.com/{REPOSITORY}/releases/tag/v1.1.0"} for x in results)
    checker = create()
    with pytest.raises(ValueError):
        checker.ignore("1.2.0")
    assert checker.ignore("1.1.0")["update"] is None
    assert create().status()["update"] is None
    now[0] += CHECK_INTERVAL
    assert checker.status()["update"] is None
    now[0] += RETRY_INTERVAL - 1
    assert create().status()["update"] is None
    assert len(calls) == 2
    now[0] += 1
    assert create().status()["update"]["version"] == "1.2.0"
    assert len(calls) == 3


def test_cache_never_trusts_an_old_platform_or_current_version(tmp_path):
    calls = []
    def empty(v, t):
        calls.append((v, t))
        return None
    for local, target in [("1.1.0","windows-x64"), ("1.1.0","windows-x64"), ("1.1.0","macos-arm64"), ("1.2.0","macos-arm64")]:
        assert SoftwareUpdate(tmp_path, local, target=target, discover=empty).status()["update"] is None
    assert len(calls) == 3
    assert release_target("Linux", "x86_64") is None


def test_each_ignored_version_stays_hidden_if_release_is_rolled_back(tmp_path):
    now = [1000.]
    versions = iter(["1.1.0", "1.2.0", "1.1.0"])
    checker = SoftwareUpdate(tmp_path, "1.0.0", target="windows-x64",
                             discover=lambda *_: next(versions), clock=lambda: now[0])
    for version in ("1.1.0", "1.2.0"):
        assert checker.status()["update"]["version"] == version
        checker.ignore(version)
        now[0] += CHECK_INTERVAL
    assert checker.status()["update"] is None


def test_routes_use_local_intent_for_ignore(tmp_path, monkeypatch):
    monkeypatch.setenv("VISUAL_DIRECTOR_ENV_FILE", str(tmp_path / "config" / "local.env"))
    app = create_app(database_path=str(tmp_path / "tasks.db"))
    checker = app.state.software_update
    assert checker.cache_path.parent == tmp_path / "config"
    checker.current, checker.target, checker.discover = "1.0.0", "windows-x64", lambda v, t: "1.1.0"
    client = TestClient(app)
    url = "/api/v1/settings/software-update"
    assert not checker.cache_path.exists()
    assert client.get(url).json()["update"]["version"] == "1.1.0"
    ignore = url + "/ignore"
    headers = {"X-Settings-Intent": "local-operator"}
    assert client.post(ignore, json={"version":"1.1.0"}).status_code == 403
    assert client.post(ignore, json={"version":"1.1.0"}, headers={**headers,"Origin":"https://example.com"}).status_code == 403
    assert client.post(ignore, json={"version":"2.0.0"}, headers=headers).status_code == 409
    assert client.post(ignore, json={"version":"1.1.0"}, headers=headers).json()["update"] is None
    assert client.get(url).json()["update"] is None
