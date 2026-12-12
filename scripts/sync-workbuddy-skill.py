"""Install clean host registrations and optionally refresh an unmodified WorkBuddy copy."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile

NAME = "wechat-visual-director"
HOSTS = {"codex": ".codex/skills", "agents": ".agents/skills", "opencode": ".config/opencode/skills"}
COMMAND = """---
description: 创建、排版或继续处理微信公众号视觉主编任务
---

加载并使用 `wechat-visual-director` Skill 处理下面的请求。严格遵守 Skill 的人工确认与密钥安全门禁。

$ARGUMENTS
""".encode("utf-8")


def plain_mode(path):
    entry = path.lstat()
    if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("redirected path")
    return entry.st_mode


def tree(root, *, require_skill=True):
    """Compare complete trees (including extra/hidden files and empty directories)."""
    if not stat.S_ISDIR(plain_mode(root)):
        raise ValueError("not a directory")
    result = {}
    todo = [root]
    while todo:
        for path in todo.pop().iterdir():
            mode = plain_mode(path)
            rel = path.relative_to(root)
            if stat.S_ISDIR(mode):
                result[rel] = None
                todo.append(path)
            elif stat.S_ISREG(mode):
                with path.open("rb") as stream:
                    result[rel] = hashlib.file_digest(stream, "sha256").digest()
            else:
                raise ValueError("non-regular file")
    if require_skill and result.get(Path("SKILL.md")) is None:
        raise ValueError("not a skill")
    return result


def skill(install, version):
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.-]{0,63}", version):
        raise ValueError("invalid version")
    versions = install / "versions"
    root = versions / version / "skills" / NAME
    for ancestor in (versions, versions / version, root.parent):
        plain_mode(ancestor)
    return root


def previous_trees(install, version):
    manifest = install / "install.json"
    if not manifest.is_file():
        return
    previous = json.loads(manifest.read_text(encoding="utf-8-sig"))
    for key in ("current_version", "previous_version"):
        v = previous.get(key)
        if v and v != version:
            try:
                yield tree(skill(install, v))
            except (OSError, ValueError):
                # An unverifiable prior package cannot prove ownership.
                continue


def sync(home, install, version):
    dest = home
    for name in (".workbuddy", "skills", NAME):
        dest = dest / name
        try:
            if not stat.S_ISDIR(plain_mode(dest)):
                return "preserved"
        except FileNotFoundError:
            return "absent"

    source = skill(install, version)
    wanted, found = tree(source), tree(dest)
    if wanted == found:
        return "current"
    if found not in previous_trees(install, version):
        return "preserved"

    # Stage next to the copy so both renames stay on one filesystem. Keep the
    # original recoverable even if another process prevents rollback.
    stage = Path(tempfile.mkdtemp(prefix=".wvd-sync-", dir=dest.parent))
    new, old = stage / "new", stage / "original"
    try:
        shutil.copytree(source, new, symlinks=True)
        if tree(new) != wanted:
            return "not_synced"
        dest.rename(old)
        try:
            if tree(old) != found:
                return "preserved"
            new.rename(dest)
        finally:
            if not os.path.lexists(dest):
                old.rename(dest)
        shutil.rmtree(old)
        return "updated"
    finally:
        if not os.path.lexists(old):
            shutil.rmtree(stage)


def checked_directory(root, relative):
    root.mkdir(parents=True, exist_ok=True)
    plain_mode(root)
    for part in Path(relative).parts:
        root = root / part
        root.mkdir(exist_ok=True)
        if not stat.S_ISDIR(plain_mode(root)):
            raise ValueError("not a directory")
    return root


def snapshot(path, command):
    if not os.path.lexists(path):
        return None
    if not command:
        return tree(path, require_skill=False)
    if not stat.S_ISREG(plain_mode(path)):
        raise ValueError("not a command file")
    return path.read_bytes()


def register(home, install, version):
    """Back up unrecognized content before replacing any of the three registrations."""
    source = skill(install, version)
    wanted = tree(source)
    official = [wanted, *previous_trees(install, version)]
    paths = {key: checked_directory(home, rel) / NAME for key, rel in HOSTS.items()}
    paths["opencode-command.md"] = checked_directory(home, ".config/opencode/commands") / (NAME + ".md")
    changes = []
    backup = None
    for key, dest in paths.items():
        command = key == "opencode-command.md"
        existing = snapshot(dest, command)
        if existing == (COMMAND if command else wanted):
            continue
        changes.append((dest, command, existing))
        if existing is None:
            continue
        if command:
            # Previous shell and Windows writers differed by BOM and line endings.
            if existing.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n") == COMMAND:
                continue
            local = {Path(key): hashlib.sha256(existing).digest()}
        else:
            local = {
                Path(key) / rel: digest for rel, digest in existing.items()
                if not any(rel in ref and ref[rel] == digest for ref in official)
            }
        if local and backup is None:
            parent = checked_directory(install, "backups/host-skills")
            backup = Path(tempfile.mkdtemp(prefix="registration-", dir=parent))
        for rel, digest in local.items():
            target = backup / rel
            if digest is None:
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            original = dest if command else dest / rel.relative_to(key)
            shutil.copy2(original, target, follow_symlinks=False)
            if not stat.S_ISREG(plain_mode(target)):
                raise ValueError("redirected backup")
            with target.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").digest() != digest:
                    raise ValueError("local file changed during backup")

    # Stage beside each destination for atomic renames, even across volumes.
    stages = []
    activated = []
    committed = False
    try:
        for dest, command, existing in changes:
            stage = Path(tempfile.mkdtemp(prefix=".wvd-sync-", dir=dest.parent))
            stages.append((dest, command, existing, stage))
            new = stage / "new"
            if command:
                new.write_bytes(COMMAND)
            else:
                shutil.copytree(source, new, symlinks=True)
            if snapshot(new, command) != (COMMAND if command else wanted):
                raise ValueError("staged registration differs")
        for dest, command, existing, stage in stages:
            old = stage / "original"
            if existing is not None:
                dest.rename(old)
            activated.append((dest, command, stage))
            if snapshot(old, command) != existing or os.path.lexists(dest):
                raise ValueError("host registration changed during install")
            (stage / "new").rename(dest)
        committed = True
    except Exception as exc:
        blocked = []
        for dest, command, stage in reversed(activated):
            try:
                if not os.path.lexists(stage / "new"):
                    if snapshot(dest, command) != (COMMAND if command else wanted):
                        raise ValueError("host changed during rollback")
                    dest.rename(stage / "new")
                if os.path.lexists(stage / "original"):
                    if os.path.lexists(dest):
                        raise ValueError("destination occupied during rollback")
                    (stage / "original").rename(dest)
            except (ValueError, OSError):
                # Keep trying the other hosts even if a single file is in use.
                blocked.append(str(stage))
        if blocked:
            raise ValueError("Rollback blocked; check these staging directories: " + ", ".join(blocked)) from exc
        raise
    finally:
        for _, _, _, stage in stages:
            if committed or not os.path.lexists(stage / "original"):
                shutil.rmtree(stage, ignore_errors=True)

    try:
        workbuddy = sync(home, install, version)
    except ValueError:
        workbuddy = "preserved"
    except OSError:
        workbuddy = "not_synced"
    return {
        "codex_skill_root": str(paths["codex"]), "generic_skill_root": str(paths["agents"]),
        "opencode_skill_root": str(paths["opencode"]), "opencode_command": str(paths["opencode-command.md"]),
        "backup_root": str(backup) if backup else None, "workbuddy_status": workbuddy,
    }


if __name__ == "__main__" and sys.argv[1:2] == ["--register"]:
    try:
        print(json.dumps(register(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])))
    except (ValueError, OSError, TypeError) as exc:
        print(json.dumps({"ok": False, "error": {"code": "host_skill_registration_failed",
              "message": "Host registration failed. Check local permissions and retry.", "retryable": True,
              "details": {"reason": str(exc)}}}))
        sys.exit(2)
elif __name__ == "__main__":
    try:
        print(sync(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]))
    except ValueError:
        print("preserved")
    except OSError:
        print("not_synced")
