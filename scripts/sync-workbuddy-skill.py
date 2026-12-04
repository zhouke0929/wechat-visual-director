"""Refresh an existing, unmodified private WorkBuddy copy. Never register a new one."""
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


def plain_mode(path):
    entry = path.lstat()
    if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("redirected path")
    return entry.st_mode


def tree(root):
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
    if result.get(Path("SKILL.md")) is None:
        raise ValueError("not a skill")
    return result


def sync(home, install, version):
    dest = home
    for name in (".workbuddy", "skills", NAME):
        dest = dest / name
        try:
            if not stat.S_ISDIR(plain_mode(dest)):
                return "preserved"
        except FileNotFoundError:
            return "absent"

    versions = install / "versions"
    def skill(v):
        if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.-]{0,63}", v):
            raise ValueError("invalid version")
        root = versions / v / "skills" / NAME
        for ancestor in (versions, versions / v, root.parent):
            plain_mode(ancestor)
        return root

    source = skill(version)
    wanted, found = tree(source), tree(dest)
    if wanted == found:
        return "current"
    manifest = install / "install.json"
    if not manifest.is_file():
        return "preserved"
    previous = json.loads(manifest.read_text(encoding="utf-8-sig"))
    for key in ("current_version", "previous_version"):
        v = previous.get(key)
        if v and v != version:
            try:
                if tree(skill(v)) == found:
                    break
            except FileNotFoundError:
                pass
    else:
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


if __name__ == "__main__":
    try:
        print(sync(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]))
    except ValueError:
        print("preserved")
    except OSError:
        print("not_synced")
