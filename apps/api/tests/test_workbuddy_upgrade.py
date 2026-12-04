"""An optional host copy must never be confused with an installer-owned directory."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
HELPER = ROOT / "scripts/sync-workbuddy-skill.py"
NAME = "wechat-visual-director"


def seed(root, marker):
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(marker, encoding="utf-8")
    (root / "reference.md").write_text(marker, encoding="utf-8")


@pytest.fixture
def versions(tmp_path):
    home, install = tmp_path / "user home", tmp_path / "program"
    old, new = [install / "versions" / v / "skills" / NAME for v in ("1.1", "1.2")]
    seed(old, "old")
    seed(new, "new")
    (install / "install.json").write_text('{"current_version":"1.1"}')
    target = home / ".workbuddy" / "skills" / NAME
    call = lambda: subprocess.check_output(
        [sys.executable, HELPER, home, install, "1.2"], text=True).strip()
    return target, old, new, call


def test_optional_existing_only_and_repeat(versions):
    target, old, new, call = versions
    assert call() == "absent" and not target.parents[1].exists()
    shutil.copytree(old, target)
    assert call() == "updated"
    assert (target / "reference.md").read_bytes() == (new / "reference.md").read_bytes()
    assert call() == "current"


@pytest.mark.parametrize("difference", ["edited", "extra", "missing", "unknown", "emptydir"])
def test_unknown_or_custom_kept(versions, difference):
    target, old, _, call = versions
    shutil.copytree(old, target)
    if difference == "edited":
        (target / "reference.md").write_text("my changes")
    elif difference == "extra":
        (target / ".notes").write_text("mine")
    elif difference == "missing":
        (target / "reference.md").unlink()
    elif difference == "emptydir":
        (target / "my folder").mkdir()
    else:
        (old.parents[3] / "install.json").unlink()
    tree = runpy.run_path(str(HELPER))["tree"]
    before = tree(target)
    assert call() == "preserved" and tree(target) == before


def test_redirected_host_is_not_written(versions, tmp_path):
    target, old, _, call = versions
    elsewhere = tmp_path / "external"
    shutil.copytree(old, elsewhere / "skills" / NAME)
    target.parents[2].mkdir()
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(target.parents[1]), str(elsewhere)],check=True)
    else:
        target.parents[1].symlink_to(elsewhere, target_is_directory=True)
    assert call() == "preserved"
    assert (elsewhere / "skills" / NAME / "SKILL.md").read_text() == "old"


def test_real_installer_refreshes_private_copy_and_reports_preserved(tmp_path):
    source, install, home = [tmp_path / d for d in ("source", "program", "host home")]
    scripts = source / "scripts"
    scripts.mkdir(parents=True)
    for name in ("install", "persistent-launcher", "uninstall", "visual-director"):
        for ext in (".ps1", ".sh", ".cmd"):
            path = ROOT / "scripts" / (name + ext)
            if path.exists():
                shutil.copy2(path, scripts)
    shutil.copy2(HELPER, scripts)
    src = source / "skills" / NAME
    shutil.copytree(ROOT / "skills" / NAME, src)
    dist = source / "apps/web/dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("ok")
    (source / ".env.example").touch()
    def install_as(v):
        (source / "VERSION").write_text(v)
        cmd = ["powershell","-NoProfile","-ExecutionPolicy","Bypass","-File",scripts/"install.ps1",
               "-Isolated","-InstallRoot",install,"-HostHome",home,"-SkipDependencies"] if os.name=="nt" else [
               "bash",scripts/"install.sh","--install-root",install,"--host-home",home,"--skip-dependencies"]
        r=subprocess.run(cmd, capture_output=True, timeout=120)
        assert r.returncode==0,(r.stdout,r.stderr)
        return json.loads(r.stdout.decode("utf-8-sig"))
    target=home/".workbuddy/skills"/NAME
    assert install_as("1.1")["host_registration"]["workbuddy_status"]=="absent"
    assert not target.parents[1].exists()
    shutil.copytree(home/".agents/skills"/NAME,target)
    (src/"SKILL.md").write_text("next version")
    assert install_as("1.2")["host_registration"]["workbuddy_status"]=="updated"
    assert (target/"SKILL.md").read_text()=="next version"
    (target/"local.md").write_text("keep")
    (src/"SKILL.md").write_text("third version")
    assert "workbuddy_skill_preserved" in install_as("1.3")["warnings"]
    assert (target/"local.md").read_text()=="keep"
    assert (target/"SKILL.md").read_text()=="next version"
    assert (home/".codex/skills"/NAME/"SKILL.md").read_text()=="third version"
