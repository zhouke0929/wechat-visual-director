"""Smoke-test the published v1.2.1 -> same-version B candidate in a disposable Mac home."""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import platform
import socket
import subprocess
import sqlite3
import sys
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path


VERSION = "1.2.1"
TASKS = "/api/v1/article-tasks"
IMAGES = Path(__file__).resolve().parents[1] / "site/assets/generated"
ARTICLE = """---
article_type: viewpoint_trend
---
# 书桌上的旧稿

整理书桌时，我翻出一份旧稿，旁边还夹着当时挑选的插图。

## 再读一遍

重读旧稿时，最先认出来的还是那张熟悉的图片。
"""


class CheckFailed(Exception):
    """Only fixed diagnostic messages are safe to print to CI."""


def check(condition, message):
    if not condition:
        raise CheckFailed(message)


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def extract(archive: Path, destination: Path, env: dict) -> Path:
    expected = Path(str(archive) + ".sha256").read_text(encoding="utf-8-sig").split()[0]
    check(sha(archive) == expected.lower(), "archive checksum mismatch")
    destination.mkdir()
    subprocess.run(["/usr/bin/tar", "-xzf", archive.resolve()], cwd=destination, env=env,
                   check=True, capture_output=True, timeout=120)
    package = destination / "wechat-visual-director"
    manifest = json.loads((package / "release-manifest.json").read_bytes())
    arch = {"arm64": "arm64", "x86_64": "x64"}[platform.machine()]
    check(manifest["platform"] == "macos" and manifest["architecture"] == arch
          and manifest["runtime_mode"] == "bundled_python" and not manifest["requires_system_python"]
          and manifest["application_version"] == VERSION
          and (package / "VERSION").read_text().strip() == VERSION
          and os.access(package / "runtime/python/bin/python3", os.X_OK),
          "wrong platform, version or runtime")
    info = subprocess.run(
        [package / "runtime/python/bin/python3", "-I", "-c", "import platform; print(platform.machine())"],
        env=env, check=True, capture_output=True, text=True, timeout=30,
    )
    check(info.stdout.strip() == platform.machine(), "wrong Python architecture")
    return package


class Workbench:
    def __init__(self, port: int):
        self.port = port
        self.web = f"http://127.0.0.1:{port}"

    def request(self, path, body=None, headers=None, *, status=None):
        # Direct loopback only: no system proxy, redirects or credential lookup.
        check(path.startswith("/"), "expected a local workbench path")
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)) as conn:
            conn.request("GET" if body is None else "POST", path, body, headers or {})
            response = conn.getresponse()
            check(response.status == status if status else 200 <= response.status < 300,
                  f"unexpected HTTP status {response.status}")
            return response.read()

    def get(self, path):
        return json.loads(self.request(path))

    def post(self, path, payload):
        return json.loads(self.request(path, json.dumps(payload).encode(), {
            "Content-Type": "application/json", "Idempotency-Key": uuid.uuid4().hex,
        }))

    def upload(self, path, field, name, mime, content, **values):
        boundary = uuid.uuid4().hex
        part = f'--{boundary}\r\nContent-Disposition: form-data; name='
        data = "".join(f'{part}"{key}"\r\n\r\n{value}\r\n' for key, value in values.items())
        data += f'{part}"{field}"; filename="{name}"\r\nContent-Type: {mime}\r\n\r\n'
        body = data.encode() + content + f"\r\n--{boundary}--\r\n".encode()
        return json.loads(self.request(path, body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}))


def create_history(api: Workbench) -> str:
    task = api.upload(TASKS, "markdown_file", "article.md", "text/markdown", ARTICLE.encode())["task"]
    url = f'{TASKS}/{task["id"]}'
    task = api.upload(url + "/preflight/findings/missing_cover/replace-asset", "image_file",
                      "cover.webp", "image/webp", (IMAGES / "campus-portfolio-desk.webp").read_bytes(),
                      expected_task_version=task["version"])["task"]
    context = api.get(url + "/editorial-brief/context")["context"]["planner_input"]
    anchor = next(b["block_id"] for b in context["article"]["blocks"] if b["type"] == "paragraph")
    api.post(url + "/generate-plans", {
        "mode": "start", "expected_task_version": task["version"],
        "planner": "host_agent", "host_model": "upgrade-fixture",
        "editorial_brief": {
            "schema_version": "editorial_brief.v0.1", "facts_locked": True,
            "article": {"article_type": context["requested_article_type"], "audience": ["编辑"],
                        "reader_task": "核对旧稿中的配图", "narrative": "跟随作者重读一份旧稿。"},
            "art_direction": {"tone": ["清晰"], "palette_roles": ["deep_navy", "warm_ivory"],
                              "style_family": "editorial_paper_cut", "avoid_recent_patterns": []},
            "sections": [], "image_intents": [{
                "anchor_block_id": anchor, "source_block_ids": [anchor], "purpose": "atmosphere",
                "necessity": "optional", "aspect_ratio": "16:9", "visual_metaphor": "书桌上的旧稿与插图",
                "forbidden_elements": ["text_in_model_image", "logo", "qr_code"],
            }],
        },
    })
    plan_id = api.get(url)["task"]["selected_plan_id"]
    plan_url = f"{url}/plans/{plan_id}"
    request, = api.get(plan_url + "/host-image-context")["requests"]
    slot_url = f'{plan_url}/image-slots/{request["image_slot_id"]}'
    fields = {k: request[k] for k in ("request_id", "expected_plan_revision", "expected_image_revision")}
    state = api.upload(slot_url + "/host-import", "image_file", "body.webp", "image/webp",
                       (IMAGES / "collaboration-workshop.webp").read_bytes(), **fields)["image_slot"]
    api.post(f'{slot_url}/candidates/{state["candidates"][0]["id"]}/accept',
             {"expected_image_revision": state["image_revision"]})
    api.post(url + "/publication-revisions", {
        "expected_task_version": api.get(url)["task"]["version"],
        "metadata": {"author": "验收号", "digest": "整理书桌时找到旧稿。",
                     "content_source_url": "", "show_cover_pic": True},
    })
    return task["id"]


def snapshot(api: Workbench, install: Path, task_id: str, *, candidate: bool) -> dict:
    """Verify what the reopened workbench can actually read, not just database row counts."""
    check([t["id"] for t in api.get(TASKS)["items"]] == [task_id], "recent task missing")
    url = f"{TASKS}/{task_id}"
    task = api.get(url)["task"]
    plan, = api.get(url + "/plans")["plans"]
    check(task["selected_plan_id"] == plan["id"] and plan["visual_system"], "missing plan or theme")
    plan_url = f'{url}/plans/{plan["id"]}'
    slot, = api.get(plan_url + "/image-slots")["items"]
    state = slot["state"]
    image, = state["candidates"]
    check(state["decision"] == "accepted" and state["selected_candidate_id"] == image["id"],
          "body image selection lost")
    cover = api.get(plan_url + "/cover-candidates")["selected_cover"]
    check(cover and cover["asset_role"] == "cover", "cover missing")
    for asset in (image, cover):
        check(hashlib.sha256(api.request(asset["content_url"])).hexdigest() == asset["output_sha256"],
              "adopted asset checksum mismatch")
    preview = api.request(plan["preview_url"])
    check(image["content_url"].encode() in preview, "selected image missing from preview")
    # Both packages use 1.2.1 and both reject stale body hashes. Check the
    # running backend independently of the installed files and frontend.
    context = api.get(url + "/editorial-brief/context")["context"]
    expected_prompt = "v0.17-comparison" if candidate else "v0.12-cover-concept"
    check(context["prompt_version"] == "host_agent_editorial_brief." + expected_prompt
          and bool(context.get("source_binding")) == candidate, "unexpected running planner")
    api.request(plan["preview_url"] + "?expected_body_hash=" + "0" * 64, status=409)
    revision = api.get(f'/api/v1/publication-revisions/{task["active_publication_revision_id"]}')
    check(task["status"] == "publication_frozen" and revision["plan_id"] == plan["id"]
          and revision["asset_summary"]["cover_count"] == revision["asset_summary"]["planned_image_count"] == 1,
          "frozen revision incomplete")
    frozen = api.request(revision["preview_url"])
    check(b"/api/v1/publication-assets/" in frozen, "frozen image missing")
    data = install / "data"
    with closing(sqlite3.connect((data / "visual-director.db").as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT markdown FROM tasks WHERE id = ?", (task_id,)).fetchone()
        check(row == (ARTICLE,), "original Markdown missing or changed")
    assets = {p.relative_to(data).as_posix(): sha(p) for folder in ("image-assets", "publication-assets")
              for p in (data / folder).rglob("*") if p.is_file()}
    check(all(asset["output_sha256"] in assets.values() for asset in (image, cover))
          and sum(k.startswith("publication-assets") for k in assets) >= 2, "asset files missing")
    return {
        "task": (task["id"], task["title"]),
        "plan": (plan["id"], plan["revision"], plan["visual_system"]),
        "adopted": (image["id"], cover["id"]),
        "preview": hashlib.sha256(preview).hexdigest(),
        "frozen": hashlib.sha256(frozen).hexdigest(),
        "revision": tuple(revision[k] for k in ("id", "visual_plan_hash", "metadata_hash", "asset_manifest_hash")),
        "assets": assets,
        "config": sha(install / "config/.env.local"),
    }


def exercise(root: Path, args) -> int:
    host, install = root / "home", root / "installed"
    host.mkdir()
    env = {"HOME": str(host), "TMPDIR": str(root), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
           "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
           "NO_PROXY": "*", "PIP_NO_INDEX": "1"}
    old = extract(args.old_archive, root / "old", env)
    new = extract(args.new_archive, root / "candidate", env)
    index = "apps/web/dist/index.html"
    check(sha(old / index) != sha(new / index), "same workbench supplied twice")
    check(sha(new / index) == sha(Path(__file__).resolve().parents[1] / index), "wrong candidate build")
    api = Workbench(args.port)
    connection = ["--api-base", api.web + "/api/v1", "--web-base", api.web]
    launcher = install / "visual-director"

    def run(label, *command):
        proc = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=180)
        check(proc.returncode == 0, f"{label} failed (exit {proc.returncode})")
        result = json.loads(proc.stdout)
        check(result["ok"], f"{label} returned failure")
        return result

    def verify_running(package, count):
        identity = api.get("/health")["runtime_identity"]
        check(identity["mode"] == "persistent" and identity["task_count"] == count
              and Path(identity["install_root"]) == install
              and Path(identity["database_path"]) == install / "data/visual-director.db",
              "unexpected workbench or data root")
        check(api.request("/") == (package / index).read_bytes(), "running workbench does not match package")

    def bootstrap(package, count):
        result = run(package.parent.name + " bootstrap", "/bin/bash", package / "scripts/bootstrap.sh",
                     "--install-root", install, "--host-home", host, "--skip-dependencies", *connection)
        continuity = result["data_continuity"]
        check(result["bundled_runtime"] and result["installation"]["runtime_match"]
              and result["first_install"] == (count == 0) and result["version"] == VERSION
              and continuity["checked"] and continuity["preserved"] and continuity["before_task_count"] == count,
              "bootstrap did not confirm runtime and continuity")
        verify_running(package, count)

    def stop():
        if launcher.is_file():
            run("stop", launcher, "stop", "--json")
            # On POSIX the launcher returns immediately after sending SIGTERM.
            for _ in range(100):
                with socket.socket() as probe:
                    if probe.connect_ex(("127.0.0.1", args.port)) != 0:
                        return
                time.sleep(0.1)
            raise CheckFailed("isolated service did not stop")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", args.port))
    try:
        bootstrap(old, 0)
        with (install / "config/.env.local").open("a", encoding="utf-8") as config:
            config.write("\n# isolated upgrade check " + uuid.uuid4().hex + "\n")
        task_id = create_history(api)
        before = snapshot(api, install, task_id, candidate=False)
        bootstrap(new, 1)
        stop()
        check(not run("reopen", launcher, "serve", *connection, "--json")["reused"], "stale runtime")
        verify_running(new, 1)
        after = snapshot(api, install, task_id, candidate=True)
        for key in before:
            check(before[key] == after[key], f"{key} changed during upgrade")
        return len(before["assets"])
    finally:
        stop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-archive", type=Path, required=True)
    parser.add_argument("--new-archive", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18934)
    args = parser.parse_args()
    try:
        check(sys.platform == "darwin", "macOS required")
        check(1024 <= args.port <= 65535, "invalid test port")
        with tempfile.TemporaryDirectory(prefix="wvd-upgrade-") as temp:
            assets = exercise(Path(temp).resolve(), args)
    except Exception as exc:
        # Never echo command output, paths, responses or local settings.
        print(json.dumps({"ok": False, "error": str(exc) if isinstance(exc, CheckFailed) else type(exc).__name__}))
        return 1
    print(json.dumps({"ok": True, "version": VERSION, "scope": "macos_v1.2.1_to_B",
                      "architecture": platform.machine(), "preserved_assets": assets}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
