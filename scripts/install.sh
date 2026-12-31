#!/usr/bin/env bash
set -euo pipefail

SOURCE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_ROOT="${HOME}/Library/Application Support/wechat-visual-director"
HOST_HOME="$HOME"
ADDRESS_ARGS=(address)
SKIP_DEPENDENCIES=0
MIGRATE_LEGACY_DATA=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --install-root) INSTALL_ROOT="$2"; shift 2 ;;
    --host-home) HOST_HOME="$2"; shift 2 ;;
    --api-base|--web-base) ADDRESS_ARGS+=("$1" "$2"); shift 2 ;;
    --skip-dependencies) SKIP_DEPENDENCIES=1; shift ;;
    --migrate-legacy-data) MIGRATE_LEGACY_DATA=1; shift ;;
    *) printf 'Unknown option: %s\n' "$1" >&2; exit 2 ;;
  esac
done

SOURCE_BUNDLED_PYTHON="$SOURCE_ROOT/runtime/python/bin/python3"
SYSTEM_PYTHON="$(command -v python3 || true)"
if [[ -x "$SOURCE_BUNDLED_PYTHON" ]]; then
  UTILITY_PYTHON="$SOURCE_BUNDLED_PYTHON"
elif [[ -n "$SYSTEM_PYTHON" ]]; then
  UTILITY_PYTHON="$SYSTEM_PYTHON"
else
  printf '%s\n' '{"ok":false,"schema_version":"skill_install_result.v0.2","error":{"code":"python_not_found","message":"Python 3.11 or newer is required for a source install. Use the self-contained macOS Release installer for normal use.","retryable":true}}'
  exit 2
fi

INSTALL_ROOT="$("$UTILITY_PYTHON" -c 'import os,sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$INSTALL_ROOT")"
HOST_HOME="$("$UTILITY_PYTHON" -c 'import os,sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$HOST_HOME")"
VERSION="$(tr -d '\r\n' < "$SOURCE_ROOT/VERSION")"
[[ "$VERSION" =~ ^[0-9A-Za-z][0-9A-Za-z.-]{0,63}$ ]] || { printf '%s\n' '{"ok":false,"error":{"code":"version_invalid"}}'; exit 2; }
[[ "$INSTALL_ROOT" != "$SOURCE_ROOT" ]] || { printf '%s\n' '{"ok":false,"error":{"code":"install_root_is_source"}}'; exit 2; }
[[ "$INSTALL_ROOT" != "/" && "$INSTALL_ROOT" != "$HOME" ]] || { printf '%s\n' '{"ok":false,"error":{"code":"unsafe_install_root"}}'; exit 2; }

VERSIONS_ROOT="$INSTALL_ROOT/versions"
VERSION_ROOT="$VERSIONS_ROOT/$VERSION"
DATA_ROOT="$INSTALL_ROOT/data"
CONFIG_ROOT="$INSTALL_ROOT/config"
RUNTIME_ROOT="$INSTALL_ROOT/runtime"
CONFIG_FILE="$CONFIG_ROOT/.env.local"
MANIFEST="$INSTALL_ROOT/install.json"
HISTORY="$CONFIG_ROOT/install-history.json"
CURRENT_ROOT_FILE="$INSTALL_ROOT/current-root"
case "$VERSION_ROOT" in
  "$INSTALL_ROOT"/versions/*) ;;
  *) printf '%s\n' '{"ok":false,"error":{"code":"unsafe_version_root"}}'; exit 2 ;;
esac

PREVIOUS_VERSION=""
if [[ -e "$MANIFEST" || -e "$HISTORY" ]]; then
  PREVIOUS_VERSION="$("$UTILITY_PYTHON" - "$MANIFEST" "$HISTORY" "$VERSION" <<'PY'
import json, re, sys
from pathlib import Path
manifest, history = map(Path, sys.argv[1:3])
pattern = r"[0-9A-Za-z][0-9A-Za-z.-]{0,63}"
code = "install_history_invalid"
try:
    if history.exists():
        previous = json.loads(history.read_text(encoding="utf-8-sig"))["last_version"]
        if not re.fullmatch(pattern, previous):
            raise ValueError
    if manifest.exists():
        code = "existing_manifest_invalid"
        payload = json.loads(manifest.read_text(encoding="utf-8-sig"))
        current, previous = payload["current_version"], payload.get("previous_version") or ""
        if not re.fullmatch(pattern, current) or (previous and not re.fullmatch(pattern, previous)):
            raise ValueError
        if current != sys.argv[3]:
            previous = current
    print(previous)
except (KeyError, OSError, TypeError, ValueError):
    print(json.dumps({"ok": False, "error": {"code": code, "message": "Invalid install metadata."}}))
    sys.exit(2)
PY
)" || { printf '%s\n' "$PREVIOUS_VERSION"; exit 2; }
fi

ADDRESS="$("$UTILITY_PYTHON" "$SOURCE_ROOT/scripts/check-upgrade-data.py" "${ADDRESS_ARGS[@]}" --install-root "$INSTALL_ROOT")" || {
  printf '%s\n' "$ADDRESS"
  exit 2
}

# Keep both sides of a reinstall on the same volume. Never unpack over a live
# interpreter, and never follow an alias to a different installation.
if [[ -L "$VERSIONS_ROOT" || -L "$VERSION_ROOT" || ( -e "$VERSION_ROOT" && ! -d "$VERSION_ROOT" ) ]]; then
  printf '%s\n' '{"ok":false,"error":{"code":"unsafe_version_root"}}'
  exit 2
fi
mkdir -p "$VERSIONS_ROOT" "$DATA_ROOT" "$CONFIG_ROOT" "$RUNTIME_ROOT" "$INSTALL_ROOT/backups"
STAGE="$(mktemp -d "$VERSIONS_ROOT/.install.XXXXXX")"
INCOMING="$STAGE/incoming"
mkdir "$INCOMING"
COMMITTED=0
ACTIVATING=0
HAD_VERSION=0
ENTRY_POINTS=(visual-director uninstall.sh install.json config/install-history.json current-root)

finish_install() {
  local result=$? failed=0 file
  trap - EXIT INT TERM HUP
  if [[ "$ACTIVATING" == 1 && "$COMMITTED" == 0 ]]; then
    # If the first rename itself failed, the original is still in place.
    if [[ -d "$STAGE/previous" || "$HAD_VERSION" == 0 ]]; then
      if [[ ! -d "$INCOMING" && -d "$VERSION_ROOT" ]]; then
        mv "$VERSION_ROOT" "$INCOMING" || failed=1
      fi
      if [[ -d "$STAGE/previous" ]]; then
        if [[ -e "$VERSION_ROOT" ]] || ! mv "$STAGE/previous" "$VERSION_ROOT"; then
          failed=1
        fi
      fi
      for file in "${ENTRY_POINTS[@]}"; do
        if [[ -f "$STAGE/saved/$file" ]]; then
          mv -f "$STAGE/saved/$file" "$INSTALL_ROOT/$file" || failed=1
        else
          rm -f "$INSTALL_ROOT/$file" || failed=1
        fi
      done
    fi
  fi
  if [[ "$failed" == 1 ]]; then
    printf 'Could not complete rollback. Retained installation files: %s\n' "$STAGE" >&2
    exit 2
  fi
  rm -rf "$STAGE" || printf 'Could not clean up staging directory: %s\n' "$STAGE" >&2
  exit "$result"
}
trap finish_install EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

(
  cd "$SOURCE_ROOT"
  tar -cf - \
    --exclude='.git' --exclude='.tmp' --exclude='.pnpm-store' --exclude='artifacts' \
    --exclude='.runtime' \
    --exclude='apps/api/.venv' --exclude='apps/api/data' --exclude='apps/web/node_modules' \
    --exclude='apps/web/.next' --exclude='.env' --exclude='.env.local' --exclude='__pycache__' --exclude='*.pyc' --exclude='*.log' \
    .
) | tar -xf - -C "$INCOMING"

[[ -f "$INCOMING/apps/web/dist/index.html" && -s "$INCOMING/apps/web/dist/index.html" ]] || {
  printf '%s\n' '{"ok":false,"error":{"code":"prebuilt_workbench_missing","message":"Release package is incomplete: prebuilt workbench is missing."}}'
  exit 2
}
for file in scripts/persistent-launcher.sh scripts/uninstall.sh scripts/visual-director.sh scripts/sync-workbuddy-skill.py; do
  if [[ ! -f "$INCOMING/$file" || ! -s "$INCOMING/$file" ]]; then
    printf '%s\n' '{"ok":false,"error":{"code":"installer_file_missing"}}'
    exit 2
  fi
done

if [[ ! -f "$INCOMING/skills/wechat-visual-director/SKILL.md" || ! -s "$INCOMING/skills/wechat-visual-director/SKILL.md" ]]; then
  printf '%s\n' '{"ok":false,"error":{"code":"skill_file_missing"}}'
  exit 2
fi
if [[ -f "$INCOMING/release-manifest.json" || -x "$INCOMING/runtime/python/bin/python3" ]]; then
  if [[ ! -x "$INCOMING/runtime/python/bin/python3" ]] ||
     ! "$INCOMING/runtime/python/bin/python3" -B -c 'import fastapi, PIL, uvicorn, visual_director.cli, visual_director.service_host, yaml'; then
    printf '%s\n' '{"ok":false,"error":{"code":"bundled_runtime_invalid","message":"The bundled Python runtime is incomplete."}}'
    exit 2
  fi
  for file in apps/api/pyproject.toml scripts/check-upgrade-data.py; do
    if [[ ! -f "$INCOMING/$file" || ! -s "$INCOMING/$file" ]]; then
      printf '%s\n' '{"ok":false,"error":{"code":"installer_file_missing"}}'
      exit 2
    fi
  done
fi

MIGRATED_DB=false
MIGRATED_IMAGES=false
MIGRATED_PUBLICATION=false
MIGRATED_CONFIG=false
if [[ "$MIGRATE_LEGACY_DATA" -eq 1 && ! -f "$DATA_ROOT/visual-director.db" && -f "$SOURCE_ROOT/apps/api/data/visual-director.db" ]]; then
  cp "$SOURCE_ROOT/apps/api/data/visual-director.db" "$DATA_ROOT/visual-director.db"
  MIGRATED_DB=true
fi
if [[ "$MIGRATE_LEGACY_DATA" -eq 1 && ! -d "$DATA_ROOT/image-assets" && -d "$SOURCE_ROOT/apps/api/data/image-assets" ]]; then
  cp -R "$SOURCE_ROOT/apps/api/data/image-assets" "$DATA_ROOT/image-assets"
  MIGRATED_IMAGES=true
fi
if [[ "$MIGRATE_LEGACY_DATA" -eq 1 && ! -d "$DATA_ROOT/publication-assets" && -d "$SOURCE_ROOT/apps/api/data/publication-assets" ]]; then
  cp -R "$SOURCE_ROOT/apps/api/data/publication-assets" "$DATA_ROOT/publication-assets"
  MIGRATED_PUBLICATION=true
fi
if [[ "$MIGRATE_LEGACY_DATA" -eq 1 && ! -f "$CONFIG_FILE" && -f "$SOURCE_ROOT/.env.local" ]]; then
  cp "$SOURCE_ROOT/.env.local" "$CONFIG_FILE"
  MIGRATED_CONFIG=true
elif [[ ! -f "$CONFIG_FILE" ]]; then
  cp "$INCOMING/.env.example" "$CONFIG_FILE"
fi

# Editable venv installs and host registration require the final absolute path.
# Keep the previous tree until those steps and all launcher writes succeed.
mkdir -p "$STAGE/saved/config"
for file in "${ENTRY_POINTS[@]}"; do
  if [[ -L "$INSTALL_ROOT/$file" || ( -e "$INSTALL_ROOT/$file" && ! -f "$INSTALL_ROOT/$file" ) ]]; then
    printf '%s\n' '{"ok":false,"error":{"code":"unsafe_install_entry"}}'
    exit 2
  fi
  if [[ -f "$INSTALL_ROOT/$file" ]]; then
    cp -p "$INSTALL_ROOT/$file" "$STAGE/saved/$file"
  fi
done
if [[ -d "$VERSION_ROOT" ]]; then HAD_VERSION=1; fi
ACTIVATING=1
if [[ "$HAD_VERSION" == 1 ]]; then mv "$VERSION_ROOT" "$STAGE/previous"; fi
mv "$INCOMING" "$VERSION_ROOT"

API_DIR="$VERSION_ROOT/apps/api"
BUNDLED_PYTHON="$VERSION_ROOT/runtime/python/bin/python3"
VENV_PYTHON="$API_DIR/.venv/bin/python"
RUNTIME_MODE="unresolved"
DEPENDENCIES_INSTALLED=false

if [[ -x "$BUNDLED_PYTHON" ]]; then
  ACTIVE_PYTHON="$BUNDLED_PYTHON"
  "$ACTIVE_PYTHON" -c 'import fastapi, PIL, uvicorn, visual_director, yaml' || {
    printf '%s\n' '{"ok":false,"error":{"code":"bundled_runtime_invalid","message":"The bundled Python runtime is incomplete."}}'
    exit 2
  }
  RUNTIME_MODE="bundled_python"
  DEPENDENCIES_INSTALLED=true
elif [[ "$SKIP_DEPENDENCIES" -eq 0 ]]; then
  [[ -n "$SYSTEM_PYTHON" ]] || { printf '%s\n' '{"ok":false,"error":{"code":"python_not_found"}}'; exit 2; }
  "$SYSTEM_PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 2)' || {
    printf '%s\n' '{"ok":false,"error":{"code":"python_version_unsupported","message":"Python 3.11 or newer is required."}}'
    exit 2
  }
  [[ -x "$VENV_PYTHON" ]] || "$SYSTEM_PYTHON" -m venv "$API_DIR/.venv"
  "$VENV_PYTHON" -m pip install --quiet --disable-pip-version-check -e "$API_DIR"
  ACTIVE_PYTHON="$VENV_PYTHON"
  RUNTIME_MODE="system_python_venv"
  DEPENDENCIES_INSTALLED=true
else
  ACTIVE_PYTHON="$UTILITY_PYTHON"
  RUNTIME_MODE="dependencies_skipped"
fi

cp "$VERSION_ROOT/scripts/persistent-launcher.sh" "$INSTALL_ROOT/visual-director"
cp "$VERSION_ROOT/scripts/uninstall.sh" "$INSTALL_ROOT/uninstall.sh"
chmod +x "$INSTALL_ROOT/visual-director" "$INSTALL_ROOT/uninstall.sh" "$VERSION_ROOT/scripts/visual-director.sh"
PYTHON_VERSION="$("$ACTIVE_PYTHON" -c 'import platform; print(platform.python_version())')"
HOST_REGISTRATION="$("$ACTIVE_PYTHON" "$VERSION_ROOT/scripts/sync-workbuddy-skill.py" --register "$HOST_HOME" "$INSTALL_ROOT" "$VERSION")" || {
  if [[ -z "$HOST_REGISTRATION" ]]; then
    HOST_REGISTRATION='{"ok":false,"error":{"code":"host_skill_registration_failed"}}'
  fi
  printf '%s\n' "$HOST_REGISTRATION"
  exit 2
}
export HOST_REGISTRATION

INSTALLED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
"$ACTIVE_PYTHON" - "$MANIFEST" "$HISTORY" "$VERSION" "$PREVIOUS_VERSION" "$INSTALL_ROOT" "$VERSION_ROOT" "$DATA_ROOT" "$CONFIG_FILE" "$RUNTIME_ROOT" "$INSTALLED_AT" "$HOST_HOME" "$RUNTIME_MODE" "$ADDRESS" <<'PY'
import json, os, sys, tempfile
from pathlib import Path
(
    manifest_path, history_path, version, previous_version, install_root,
    version_root, data_root, config_file, runtime_root, installed_at,
    host_home, runtime_mode, address,
) = sys.argv[1:]
manifest = {
    "schema_version": "persistent_install.v0.2",
    "current_version": version,
    "previous_version": previous_version or None,
    "install_root": install_root,
    "current_root": version_root,
    "data_root": data_root,
    "config_file": config_file,
    "runtime_root": runtime_root,
    "launcher": f"{install_root}/visual-director",
    "uninstaller": f"{install_root}/uninstall.sh",
    "runtime_mode": runtime_mode,
    **json.loads(address),
    "host_registration": json.loads(os.environ["HOST_REGISTRATION"]),
    "installed_at": installed_at,
}
history = {
    "schema_version": "install_history.v0.1",
    "last_version": version,
    "data_root": data_root,
    "last_install_at": installed_at,
    "last_uninstall_at": None,
}
def write_atomic(path, text):
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(text)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)

try:
    write_atomic(Path(manifest_path), json.dumps(manifest, ensure_ascii=False, indent=2))
    write_atomic(Path(history_path), json.dumps(history, ensure_ascii=False, indent=2))
    write_atomic(Path(install_root) / "current-root", version_root + "\n")
except OSError:
    print(json.dumps({"ok": False, "error": {"code": "install_metadata_write_failed",
                      "details": {"backup_root": manifest["host_registration"]["backup_root"]}}}))
    sys.exit(2)
PY

"$ACTIVE_PYTHON" - "$VERSION" "$PREVIOUS_VERSION" "$INSTALL_ROOT" "$VERSION_ROOT" "$DATA_ROOT" "$CONFIG_FILE" "$RUNTIME_ROOT" "$HOST_HOME" "$RUNTIME_MODE" "$PYTHON_VERSION" "$DEPENDENCIES_INSTALLED" "$MIGRATED_DB" "$MIGRATED_IMAGES" "$MIGRATED_PUBLICATION" "$MIGRATED_CONFIG" "$MIGRATE_LEGACY_DATA" <<'PY'
import json, os, sys
(
    version, previous_version, install_root, version_root, data_root,
    config_file, runtime_root, host_home, runtime_mode, python_version,
    dependencies_installed, migrated_db, migrated_images,
    migrated_publication, migrated_config, migration_requested,
) = sys.argv[1:]
as_bool = lambda value: value.lower() in {"1", "true", "yes"}
registration = json.loads(os.environ["HOST_REGISTRATION"])
workbuddy = registration["workbuddy_status"]
warnings = [f"workbuddy_skill_{workbuddy}"] if workbuddy in ("preserved", "not_synced") else []
if registration["backup_root"]:
    warnings.extend(["host_skill_local_changes_backed_up", f"host_skill_backup: {registration['backup_root']}"])
payload = {
    "ok": True,
    "schema_version": "skill_install_result.v0.2",
    "install_mode": "persistent",
    "platform": "macos",
    "version": version,
    "previous_version": previous_version or None,
    "install_root": install_root,
    "app_root": version_root,
    "data_root": data_root,
    "config_file": config_file,
    "runtime_root": runtime_root,
    "launcher": f"{install_root}/visual-director",
    "uninstaller": f"{install_root}/uninstall.sh",
    "skill_root": f"{host_home}/.agents/skills/wechat-visual-director",
    "host_registration": registration,
    "dependencies_installed": as_bool(dependencies_installed),
    "runtime_mode": runtime_mode,
    "python_version": python_version,
    "bundled_runtime": runtime_mode == "bundled_python",
    "production_workbench_built": True,
    "warnings": warnings,
    "migrated": {
        "database": as_bool(migrated_db),
        "image_assets": as_bool(migrated_images),
        "publication_assets": as_bool(migrated_publication),
        "config": as_bool(migrated_config),
    },
    "legacy_data_migration_requested": as_bool(migration_requested),
    "next_action": "run_doctor",
}
print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
PY
COMMITTED=1
