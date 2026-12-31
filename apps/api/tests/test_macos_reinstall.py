"""Exercise the bash installer in a disposable source tree, without network or a real host."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from installer_fixture import copy_install_checks


SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


@pytest.fixture
def mac_install(tmp_path):
    src, app, home = (tmp_path / p for p in ("source", "old installation", "host"))
    home.mkdir()
    (src / "scripts").mkdir(parents=True)
    copy_install_checks(src)
    for file in ("install.sh", "visual-director.sh", "persistent-launcher.sh",
                 "uninstall.sh", "sync-workbuddy-skill.py"):
        shutil.copy2(SCRIPTS / file, src / "scripts")
    (src / "VERSION").write_text("1.2.0")
    (src / ".env.example").write_text("FIXTURE=1")
    skill = src / "skills/wechat-visual-director/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("old skill")
    index = src / "apps/web/dist/index.html"
    index.parent.mkdir(parents=True)
    index.write_text("old workbench")
    cmd = ["bash", "scripts/install.sh"]
    env = dict(os.environ, HOME=str(home), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    if os.name == "nt":
        # MSYS converts POSIX paths on entry to a native interpreter, not on stdout.
        git = shutil.which("git")
        bash = Path(git).parents[1] / "bin/bash.exe" if git else None
        if not bash or not bash.exists():
            pytest.skip("Git Bash unavailable; run on macOS")
        env["TEST_PYTHON"] = sys.executable
        cmd = [str(bash), "-c", r'''
python3() {
    if [[ "$1" == -c && "$2" == *os.path.abspath* ]]; then
        cygpath -au "$3"
    else
        "$TEST_PYTHON" "$@" | tr -d '\r'
        return "${PIPESTATUS[0]}"
    fi
}
source scripts/install.sh --install-root "$(cygpath -au "$1")" --host-home "$(cygpath -au "$2")" --skip-dependencies "${@:3}"
''', "test", str(app), str(home)]
    else:
        cmd += ["--install-root", str(app), "--host-home", str(home), "--skip-dependencies"]

    def run(*args):
        return subprocess.run([*cmd, *args], cwd=src, env=env, capture_output=True, timeout=60)

    first = run("--web-base", "http://127.0.0.1:19981")
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert json.loads(first.stdout)["ok"]
    manifest = json.loads((app / "install.json").read_text(encoding="utf-8"))
    assert manifest["api_base"] == "http://127.0.0.1:19981/api/v1"
    assert manifest["web_base"] == "http://127.0.0.1:19981"
    (app / "data/keep").write_bytes(b"article")
    (app / "config/.env.local").write_bytes(b"changed locally")
    index.write_text("new workbench")
    return src, app, run


def test_bad_address_leaves_installed_software_intact(mac_install):
    _, app, run = mac_install
    before = (app / "install.json").read_bytes()
    result = run("--api-base", "http://127.0.0.1:3/api/v1", "--web-base", "http://127.0.0.1:4")
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"]["code"] == "invalid_workbench_address"
    assert (app / "install.json").read_bytes() == before


@pytest.mark.parametrize("defect", ["workbench", "runtime", "registration", "metadata", "none"])
def test_same_version_activation(mac_install, defect):
    src, app, run = mac_install
    previous = {f: f.read_bytes() for f in app.rglob("*") if f.is_file()}
    with (src / "scripts/persistent-launcher.sh").open("a", encoding="utf-8", newline="\n") as file:
        file.write("\n# candidate launcher\n")
    if defect == "workbench":
        (src / "apps/web/dist/index.html").unlink()
    if defect == "runtime":
        (src / "release-manifest.json").write_text("{}")
    if defect == "registration":
        (src / "scripts/sync-workbuddy-skill.py").write_text("raise SystemExit(2)")
    if defect == "metadata":
        # Simulate an I/O fault after replacing install.json. Only the disposable
        # source copy is changed; the shipped installer has no test switch.
        installer = src / "scripts/install.sh"
        before = "    write_atomic(Path(history_path),"
        script = installer.read_text(encoding="utf-8")
        assert script.count(before) == 1
        installer.write_text(script.replace(before, "    raise OSError('disk full')\n" + before),
                             encoding="utf-8", newline="\n")
    result = run()
    if defect == "none":
        manifest = json.loads((app / "install.json").read_text(encoding="utf-8"))
        assert manifest["api_base"] == "http://127.0.0.1:19981/api/v1"
        assert manifest["web_base"] == "http://127.0.0.1:19981"
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert (app / "versions/1.2.0/apps/web/dist/index.html").read_text() == "new workbench"
        assert b"# candidate launcher" in (app / "visual-director").read_bytes()
    else:
        assert result.returncode != 0, result.stdout
        if defect == "metadata":
            assert json.loads(result.stdout)["error"]["code"] == "install_metadata_write_failed"
        assert {f: f.read_bytes() for f in previous if f.exists()} == previous
    assert (app / "data/keep").read_bytes() == b"article"
    assert (app / "config/.env.local").read_bytes() == b"changed locally"
    assert [p.name for p in (app / "versions").iterdir()] == ["1.2.0"]
