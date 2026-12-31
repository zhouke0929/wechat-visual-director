#!/usr/bin/env bash
set -euo pipefail

ARCHIVE_PATH=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --archive-path) ARCHIVE_PATH="$2"; shift 2 ;;
    *) printf 'Unknown option: %s\n' "$1" >&2; exit 2 ;;
  esac
done
[[ -f "$ARCHIVE_PATH" ]] || { printf 'Archive not found: %s\n' "$ARCHIVE_PATH" >&2; exit 2; }
[[ "$(uname -s)" == Darwin ]] || { printf 'Run the package test on macOS.\n' >&2; exit 2; }
case "$(uname -m)" in
  arm64) ARCHITECTURE="arm64" ;;
  x86_64) ARCHITECTURE="x64" ;;
  *) printf 'Unsupported Mac architecture.\n' >&2; exit 2 ;;
esac
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(tr -d '\r\n' < "$ROOT/VERSION")"
ARCHIVE_NAME="wechat-visual-director-macos-$ARCHITECTURE-v$VERSION.tar.gz"
[[ "$(basename "$ARCHIVE_PATH")" == "$ARCHIVE_NAME" && -f "$ARCHIVE_PATH.sha256" ]] || {
  printf 'Expected %s and its .sha256 file.\n' "$ARCHIVE_NAME" >&2; exit 2
}
SHA256="$(shasum -a 256 "$ARCHIVE_PATH" | awk '{print $1}')"
[[ "$(< "$ARCHIVE_PATH.sha256")" == "$SHA256  $ARCHIVE_NAME" ]] || {
  printf 'SHA-256 verification failed: %s\n' "$ARCHIVE_NAME" >&2; exit 2
}

TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/wechat-visual-director-package-test.XXXXXX")"
INSTALL_ROOT="$TEMP_ROOT/installed"
HOST_HOME="$TEMP_ROOT/host-home"
EXTRACT_ROOT="$TEMP_ROOT/extracted"
mkdir -p "$EXTRACT_ROOT" "$HOST_HOME"

# Keep the runtime's host discovery aligned with the isolated registration
# target passed to the installer. Real users naturally have both values equal.
export HOME="$HOST_HOME" VISUAL_DIRECTOR_HOST_HOME="$HOST_HOME"
unset VISUAL_DIRECTOR_WEB_DIST PYTHONHOME PYTHONPATH PYTHONOPTIMIZE
unset VISUAL_DIRECTOR_WEB_BASE VISUAL_DIRECTOR_API_BASE
export NO_PROXY=127.0.0.1 no_proxy=127.0.0.1 PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1

cleanup() {
  if [[ -x "$INSTALL_ROOT/visual-director" ]]; then
    "$INSTALL_ROOT/visual-director" stop --json >/dev/null 2>&1 || true
  fi
  rm -rf "$TEMP_ROOT"
}
trap cleanup EXIT

tar -xzf "$ARCHIVE_PATH" -C "$EXTRACT_ROOT"
PACKAGE_ROOT="$EXTRACT_ROOT/wechat-visual-director"
PACKAGE_PYTHON="$PACKAGE_ROOT/runtime/python/bin/python3"
[[ -x "$PACKAGE_PYTHON" ]] || { printf 'Bundled Python is missing.\n' >&2; exit 2; }

SHADOW_BIN="$TEMP_ROOT/shadow-bin"
mkdir -p "$SHADOW_BIN"
printf '%s\n' '#!/usr/bin/env bash' 'echo "system python must not be used" >&2' 'exit 91' > "$SHADOW_BIN/python3"
chmod +x "$SHADOW_BIN/python3"
export PATH="$SHADOW_BIN:/usr/bin:/bin:/usr/sbin:/sbin"

# Verify the interpreter's actual architecture too (Rosetta can run x64 on arm64).
# Pick a private loopback port so even the pre-install probe avoids the user's app.
WEB_BASE="$("$PACKAGE_PYTHON" - "$PACKAGE_ROOT" "$VERSION" "$ARCHITECTURE" <<'PY'
import json, platform, socket, sys
from pathlib import Path
root, version, arch = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
manifest = json.loads((root / "release-manifest.json").read_text(encoding="utf-8"))
assert manifest["schema_version"] == "release_package.v0.1"
assert manifest["application"] == "wechat-visual-director"
assert manifest["application_version"] == (root / "VERSION").read_text().strip() == version
assert manifest["platform"] == "macos" and sys.platform == "darwin"
assert manifest["architecture"] == arch == {"arm64": "arm64", "x86_64": "x64"}[platform.machine()]
assert manifest["runtime_mode"] == "bundled_python" and manifest["requires_system_python"] is False
assert manifest["python_runtime"] == platform.python_version()
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    assert sock.getsockname()[1] >= 10000, "Expected an ephemeral high port."
    print(f"http://127.0.0.1:{sock.getsockname()[1]}")
PY
)"
API_BASE="$WEB_BASE/api/v1"
bootstrap() {
  bash "$PACKAGE_ROOT/scripts/bootstrap.sh" --install-root "$INSTALL_ROOT" --host-home "$HOST_HOME"
}

# Exercise the documented no-argument entry with the system Bash, not Homebrew.
# Serve the candidate archive locally; only redirect the bootstrap target/port
# after checking that the installer really passed no optional arguments.
TEST_ARCHIVE="$ARCHIVE_PATH" TEST_ROOT="$ROOT" TEST_INSTALL="$INSTALL_ROOT" TEST_WEB_BASE="$WEB_BASE" \
  /bin/bash -s > "$TEMP_ROOT/bootstrap.json" <<'BASH'
set -euo pipefail
curl() {
  if [[ "$#" == 2 && "$2" == */main/VERSION ]]; then
    cat "$TEST_ROOT/VERSION"
    return
  fi
  while [[ "$#" -gt 3 ]]; do shift; done
  [[ "$#" == 3 && "$2" == -o ]] || return 2
  case "$1" in
    */"${TEST_ARCHIVE##*/}") cp "$TEST_ARCHIVE" "$3" ;;
    */"${TEST_ARCHIVE##*/}.sha256") cp "$TEST_ARCHIVE.sha256" "$3" ;;
    *) return 2 ;;
  esac
}
bash() {
  [[ "$#" == 1 && "$1" == */scripts/bootstrap.sh ]] || return 2
  /bin/bash "$1" --install-root "$TEST_INSTALL" --host-home "$HOME" \
    --api-base "$TEST_WEB_BASE/api/v1" --web-base "$TEST_WEB_BASE"
}
source "$TEST_ROOT/scripts/install-release.sh"
BASH
"$PACKAGE_PYTHON" - "$TEMP_ROOT/bootstrap.json" "$WEB_BASE" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
assert payload["install_source"] == "github_release", payload
assert payload["web_base"] == sys.argv[2] and payload["api_base"] == sys.argv[2] + "/api/v1", payload
assert payload["ok"] is True, payload
assert payload["first_install"] is True, payload
assert payload["runtime_mode"] == "bundled_python", payload
assert payload["bundled_runtime"] is True, payload
assert payload["installation"]["persistent"] is True, payload
assert payload["installation"]["version_match"] is True, payload
assert payload["installation"]["runtime_match"] is True, payload
assert payload["data_continuity"]["checked"] is True, payload
assert payload["data_continuity"]["preserved"] is True, payload
assert payload["capabilities"]["host_skill_registered"] is True, payload
assert payload["onboarding_pending"] is True, payload
assert len(payload["first_run_guide"]["lines"]) == 4, payload
PY

for SKILL_ROOT in "$HOST_HOME/.codex/skills/wechat-visual-director" "$HOST_HOME/.agents/skills/wechat-visual-director" "$HOST_HOME/.config/opencode/skills/wechat-visual-director"; do
  [[ -f "$SKILL_ROOT/SKILL.md" ]] || { printf 'Lightweight Skill registration is missing: %s\n' "$SKILL_ROOT" >&2; exit 2; }
  [[ ! -e "$SKILL_ROOT/apps" && ! -e "$SKILL_ROOT/docs" && ! -e "$SKILL_ROOT/.github" ]] || {
    printf 'Source directories leaked into lightweight Skill registration: %s\n' "$SKILL_ROOT" >&2
    exit 2
  }
done

cp "$INSTALL_ROOT/runtime/runtime.json" "$TEMP_ROOT/started.json"
"$INSTALL_ROOT/visual-director" doctor --json > "$TEMP_ROOT/doctor.json"
"$PACKAGE_PYTHON" - "$TEMP_ROOT/doctor.json" "$WEB_BASE" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
assert payload["ok"] is True, payload
assert payload["web_base"] == sys.argv[2] and payload["api_base"] == sys.argv[2] + "/api/v1", payload
assert payload["installation"]["runtime_match"] is True, payload
assert payload["setup"]["onboarding_pending"] is True, payload
assert len(payload["setup"]["first_run_guide"]["lines"]) == 4, payload
PY

"$PACKAGE_PYTHON" - "$API_BASE" <<'PY'
import json, sys, urllib.request
with urllib.request.urlopen(sys.argv[1] + "/theme-gallery", timeout=60) as response:
    gallery = json.load(response)
assert gallery["schema_version"] == "theme_gallery.v0.5"
assert len(gallery["themes"]) == 26
for theme in gallery["themes"]:
    assert len(theme["foundation_specimens"]) == 14, theme["id"]
    assert len(theme["components"]) == 12, theme["id"]
    assert theme["article_preview_html"], theme["id"]
PY

SAMPLE="$PACKAGE_ROOT/samples/skill-alpha/canonical-article.md"
COVER="$PACKAGE_ROOT/assets/identity/mascot.png"
"$INSTALL_ROOT/visual-director" task create --file "$SAMPLE" --json > "$TEMP_ROOT/task.json"
"$INSTALL_ROOT/visual-director" task list --json > "$TEMP_ROOT/ready.json"
"$INSTALL_ROOT/visual-director" task list --include-unplanned --json > "$TEMP_ROOT/task-list.json"
"$PACKAGE_PYTHON" - "$TEMP_ROOT/task.json" "$TEMP_ROOT/task-list.json" "$TEMP_ROOT/ready.json" <<'PY'
import json, sys
task, listing, ready = [json.load(open(path, encoding="utf-8")) for path in sys.argv[1:]]
assert task["ok"] is True and task["opened"] is False and task["review_url"] is None, task
assert ready["ok"] is True and ready["total"] == 0, ready
assert listing["ok"] is True and listing["total"] == 1, listing
assert listing["items"][0]["id"] == task["task_id"], listing
assert listing["items"][0]["review_url"] is None, listing
PY

TASK_ID="$("$PACKAGE_PYTHON" -c 'import json,sys;print(json.load(open(sys.argv[1]))["task_id"])' "$TEMP_ROOT/task.json")"
"$PACKAGE_PYTHON" -B "$ROOT/scripts/check-package-endpoint.py" "$INSTALL_ROOT" "$HOST_HOME" "$WEB_BASE" "$TASK_ID"

# Give the existing draft an actual asset and distinguish user config from defaults.
TASK_URL="$API_BASE/article-tasks/$TASK_ID"
TASK_VERSION="$(curl -q -fsS --max-time 15 "$TASK_URL" | "$PACKAGE_PYTHON" -c 'import sys,json;print(json.load(sys.stdin)["task"]["version"])')"
curl -q -fsS --max-time 30 -F "expected_task_version=$TASK_VERSION" -F "image_file=@$COVER;type=image/png" \
  "$TASK_URL/preflight/findings/missing_cover/replace-asset" > "$TEMP_ROOT/with-cover.json"
printf '\n# macOS package test: preserve this setting\n' >> "$INSTALL_ROOT/config/.env.local"
cp "$INSTALL_ROOT/config/.env.local" "$TEMP_ROOT/config.original"

check_draft() {
  cmp "$TEMP_ROOT/config.original" "$INSTALL_ROOT/config/.env.local"
  "$INSTALL_ROOT/visual-director" task status "$TASK_ID" --json > "$TEMP_ROOT/restored.json"
  "$PACKAGE_PYTHON" - "$TEMP_ROOT" "$TASK_URL" "$SAMPLE" "$COVER" <<'PY'
import json, sqlite3, sys
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen
root, url, sample, cover = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])
restored = json.loads((root / "restored.json").read_text())
before = json.loads((root / "with-cover.json").read_text())
task_id = before["task"]["id"]
assert restored["ok"] and restored["task_id"] == task_id and restored["review_url"] is None, restored
with urlopen(url, timeout=15) as response:
    current = json.load(response)
assert current["task"] == before["task"] and current["input_summary"] == before["input_summary"]
db = (root / "installed/data/visual-director.db").resolve()
with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
    row = conn.execute("SELECT markdown FROM tasks WHERE id=?", (task_id,)).fetchone()
    assert row == (sample.read_bytes().decode("utf-8"),), "The original markdown changed."
findings = current["input_summary"]["preflight_report"]["findings"]
asset = next(f["resolution_evidence"] for f in findings if f["code"] == "missing_cover")
with urlopen(urljoin(url, asset["content_url"]), timeout=15) as response:
    assert response.read() == cover.read_bytes(), "The original cover is no longer usable."
PY
}

bootstrap > "$TEMP_ROOT/upgrade.json"
"$PACKAGE_PYTHON" - "$TEMP_ROOT/upgrade.json" "$WEB_BASE" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
assert payload["ok"] is True, payload
assert payload["first_install"] is False, payload
assert payload["web_base"] == sys.argv[2] and payload["api_base"] == sys.argv[2] + "/api/v1", payload
assert payload["installation"]["runtime_match"] is True, payload
assert payload["data_continuity"]["preserved"] is True, payload
assert payload["data_continuity"]["before_task_count"] == 1, payload
assert payload["installation"]["running_task_count"] == 1, payload
PY
check_draft

# N03: damage only the extracted input. The persistent launcher must cold-start
# the previous program even though both packages have exactly the same VERSION.
IFS= read -r ACTIVE_ROOT < "$INSTALL_ROOT/current-root"
cp "$INSTALL_ROOT/install.json" "$TEMP_ROOT/install.original"
cp "$INSTALL_ROOT/config/install-history.json" "$TEMP_ROOT/history.original"
cp "$ACTIVE_ROOT/apps/web/dist/index.html" "$TEMP_ROOT/index.original"
printf 'incomplete package\n' > "$PACKAGE_ROOT/n03-incomplete"
check_failed_reinstall() {
  printf 'Testing same-version reinstall: %s.\n' "$1" >&2
  if bootstrap > "$TEMP_ROOT/rejected.json"; then
    printf 'Incomplete package was accepted.\n' >&2; exit 2
  fi
  cmp "$TEMP_ROOT/install.original" "$INSTALL_ROOT/install.json"
  cmp "$TEMP_ROOT/history.original" "$INSTALL_ROOT/config/install-history.json"
  [[ "$(< "$INSTALL_ROOT/current-root")" == "$ACTIVE_ROOT" && ! -e "$ACTIVE_ROOT/n03-incomplete" ]] || {
    printf 'Failed reinstall replaced the active program.\n' >&2; exit 2
  }
  "$INSTALL_ROOT/visual-director" serve --json > "$TEMP_ROOT/restarted.json"
  "$INSTALL_ROOT/visual-director" doctor --json > "$TEMP_ROOT/doctor.json"
  "$PACKAGE_PYTHON" - "$TEMP_ROOT/rejected.json" "$TEMP_ROOT/restarted.json" "$TEMP_ROOT/doctor.json" <<'PY'
import json, sys
rejected, restart, doctor = [json.load(open(path, encoding="utf-8")) for path in sys.argv[1:]]
assert rejected["ok"] is False and rejected["error"]["code"] == "install_failed", rejected
assert restart["ok"] and restart["started"]["api"] and not restart["reused"], restart
assert doctor["ok"] and doctor["core_ready"] and doctor["workbench_ready"], doctor
assert doctor["capabilities"]["host_skill_registered"], doctor
assert doctor["installation"]["runtime_match"] and doctor["installation"]["version_match"], doctor
assert doctor["installation"]["running_task_count"] == 1, doctor
PY
  curl -q -fsS --max-time 15 "$WEB_BASE/" | cmp "$TEMP_ROOT/index.original" -
  check_draft
}
INDEX="$PACKAGE_ROOT/apps/web/dist/index.html"
mv "$INDEX" "$TEMP_ROOT/omitted-index.html"
check_failed_reinstall "missing workbench"
mv "$TEMP_ROOT/omitted-index.html" "$INDEX"
mv "$PACKAGE_ROOT/apps/api/pyproject.toml" "$TEMP_ROOT/omitted-pyproject.toml"
check_failed_reinstall "missing API layout"
mv "$TEMP_ROOT/omitted-pyproject.toml" "$PACKAGE_ROOT/apps/api/pyproject.toml"

# Keep the interpreter usable for the upgrade preflight; break the installed
# dependency probe itself rather than failing before the installer runs.
PYTHON_MINOR="$("$PACKAGE_PYTHON" -c 'import sys; print("%s.%s" % sys.version_info[:2])')"
UVICORN="$PACKAGE_ROOT/runtime/python/lib/python$PYTHON_MINOR/site-packages/uvicorn"
mv "$UVICORN" "$TEMP_ROOT/omitted-uvicorn"
check_failed_reinstall "missing runtime dependency"
mv "$TEMP_ROOT/omitted-uvicorn" "$UVICORN"

# Fail *after* the directory swap. Mark the attempt only if the new registration
# helper actually ran at the active path, not just in a staging directory.
printf '\n<!-- replacement that must not go live -->\n' >> "$INDEX"
printf '%s\n' \
  'from pathlib import Path' \
  'import sys' \
  'active = Path(sys.argv[3], "current-root").read_text().strip()' \
  'if Path(__file__).resolve().parents[1] == Path(active).resolve():' \
  '    Path(sys.argv[2], "registration-attempted").touch()' \
  'raise SystemExit(2)' > "$PACKAGE_ROOT/scripts/sync-workbuddy-skill.py"
check_failed_reinstall "host registration rejected after activation"
[[ -f "$HOST_HOME/registration-attempted" ]] || { printf 'Registration fault was not reached.\n' >&2; exit 2; }

printf 'preserve-me\n' > "$INSTALL_ROOT/data/package-test-marker.txt"
"$INSTALL_ROOT/visual-director" stop --json >/dev/null
bash "$INSTALL_ROOT/uninstall.sh" --install-root "$INSTALL_ROOT" --host-home "$HOST_HOME" > "$TEMP_ROOT/uninstall.json"
[[ ! -e "$HOST_HOME/.codex/skills/wechat-visual-director" ]] || { printf 'Codex Skill registration survived uninstall.\n' >&2; exit 2; }
"$PACKAGE_PYTHON" - "$TEMP_ROOT/uninstall.json" "$INSTALL_ROOT/data/package-test-marker.txt" <<'PY'
import json, pathlib, sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
assert payload["ok"] is True, payload
assert payload["mode"] == "preserve_data", payload
assert pathlib.Path(sys.argv[2]).is_file()
PY

printf '{"ok":true,"schema_version":"macos_release_smoke_test.v0.1","version":"%s","architecture":"%s","sha256":"%s","failed_reinstalls_recovered":4}\n' \
  "$VERSION" "$ARCHITECTURE" "$SHA256"
