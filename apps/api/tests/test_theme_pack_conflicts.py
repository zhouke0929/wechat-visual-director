"""Local writer behavior; the real renderer gate is in test_theme_install_gate."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from test_theme_review import manifest
from visual_director import theme_packs as packs
from visual_director.component_catalog import VISUAL_SYSTEM_ORDER


def restart(root):
    packs.configure_theme_packs(root, reserved_ids=VISUAL_SYSTEM_ORDER)


@pytest.fixture
def root(tmp_path, monkeypatch):
    for name in ("_pack_dir", "_reserved_ids", "_installed", "_load_errors"):
        monkeypatch.setattr(packs, name, getattr(packs, name))
    monkeypatch.setattr(packs, "check_theme_pack_delivery", lambda item: {"checked_id": item["id"]})
    restart(tmp_path / "theme-packs")
    return packs.theme_pack_directory()


def theme(name="林间手记"):
    return {**manifest(), "id": "forest_notes", "name": name}


def install(item, action=None, token=None):
    return packs.install_theme_pack_bytes(json.dumps(item).encode(), "theme.json", with_report=True,
                                          action=action, expected_conflict=token)


def conflict(item):
    with pytest.raises(packs.ThemePackError) as error:
        install(item)
    assert error.value.code == "theme_pack_conflict"
    return error.value.conflict


def replace(item):
    return install(item, "replace", conflict(item)["token"])


def snapshot(root):
    return {file.relative_to(root): (file.stat().st_mtime_ns, file.read_bytes())
            for file in root.rglob("*") if file.is_file()}


def changed(call, *args):
    with pytest.raises(packs.ThemePackError) as error:
        call(*args)
    assert error.value.code == "theme_pack_changed"


def test_normalized_reimport_from_archive_and_cancel_do_not_rewrite_files(root):
    original = install(theme())
    assert original["outcome"] == "installed" and "undo_token" not in original
    before = snapshot(root)
    same = theme(" 林间手记 ")
    same["palette"]["primary"] = same["palette"]["primary"].lower()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("proposal/theme.json", json.dumps(same, sort_keys=True, indent=4))
    result = packs.install_theme_pack_bytes(archive.getvalue(), "pack.vdtheme", with_report=True)
    assert result == {**original, "outcome": "unchanged"}
    pending = conflict(theme("夏日来信"))
    assert pending["current"]["name"] == "林间手记" and pending["incoming"]["name"] == "夏日来信"
    assert pending["changed_fields"] == ["name"]
    for summary in (pending["current"], pending["incoming"]):
        assert set(summary) == {"id", "name", "version", "description", "palette"}
        assert summary["id"] == same["id"] and summary["version"] == same["version"]
    assert pending["token"] == conflict(theme("夏日来信"))["token"]
    assert snapshot(root) == before
    assert packs.installed_theme_packs() == [original["manifest"]]


def test_conflict_lists_hidden_top_level_changes_without_exposing_values(root):
    install(theme())
    incoming = theme()
    del incoming["design_system"]
    incoming["author"] = "不同作者"
    incoming["tone"] = ["不同语气"]
    pending = conflict(incoming)
    assert pending["current"] == pending["incoming"]
    assert pending["changed_fields"] == ["author", "design_system", "tone"]
    assert "不同作者" not in json.dumps(pending, ensure_ascii=False)


def test_locked_parent_allows_read_only_startup_but_never_unlocked_writes(root, monkeypatch):
    old = install(theme())["manifest"]
    real_open = Path.open

    def locked(path, *args, **kwargs):
        if path.name == ".theme-packs.lock":
            raise PermissionError("read-only parent")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", locked)
    restart(root)
    assert packs.installed_theme_packs() == [old]
    with pytest.raises(packs.ThemePackError) as error:
        install({**old, "id": "new_theme"})
    assert error.value.code == "theme_pack_install_failed"
    assert packs.installed_theme_packs() == [old]


def test_unrecognized_backup_blocks_only_its_own_id(root):
    first = install(theme())["manifest"]
    backup = root / ".other_pack.backup"
    backup.mkdir()
    (backup / "owner.txt").write_text("untouched")
    before = snapshot(root)
    restart(root)
    assert packs.theme_pack(first["id"]) == first
    with pytest.raises(packs.ThemePackError) as error:
        install({**theme(), "id": "other_pack"})
    assert error.value.code == "theme_pack_install_failed"
    assert before == snapshot(root)
    assert replace(theme("夏日来信"))["outcome"] == "replaced"
    assert (backup / "owner.txt").read_text() == "untouched"


def test_repair_preserves_original_bytes_through_failure_replace_and_undo(root, monkeypatch):
    item = theme()
    directory = root / item["id"]
    directory.mkdir()
    file = directory / "theme.json"
    original = b"\xffinvalid\x00\r\n"
    file.write_bytes(original)
    restart(root)
    assert packs.theme_pack_load_errors()
    before = snapshot(root)
    real_write = Path.write_bytes

    def interrupted(path, data):
        if path.name == packs._ORIGINAL_FILE:
            raise OSError("interrupted while saving the damaged original")
        return real_write(path, data)

    with monkeypatch.context() as broken, pytest.raises(packs.ThemePackError) as error:
        broken.setattr(Path, "write_bytes", interrupted)
        install(item)
    assert error.value.code == "theme_pack_install_failed" and snapshot(root) == before
    result = install(item)
    assert result["delivery_report"]["installation_warnings"] == ["original_theme_file_retained"]
    saved = directory / packs._ORIGINAL_FILE
    assert saved.read_bytes() == original and not packs.theme_pack_load_errors()
    second = replace(theme("另一版"))
    restart(root)
    assert saved.read_bytes() == original
    packs.undo_theme_pack_replace(item["id"], second["undo_token"])
    restart(root)
    assert packs.theme_pack(item["id"]) == result["manifest"] and saved.read_bytes() == original
    with zipfile.ZipFile(io.BytesIO(packs.export_theme_pack(item["id"]))) as archive:
        assert archive.namelist() == ["theme.json"]
    file.write_bytes(b"a second damaged file")
    restart(root)
    before = snapshot(root)
    with pytest.raises(packs.ThemePackError, match="另一份损坏"):
        install(item)
    assert snapshot(root) == before


def test_remove_checks_the_exact_generation_visible_in_the_gallery(root):
    first = install(theme())["manifest"]
    key = first["id"]
    with packs.theme_pack_read():
        revision = packs.theme_pack_revision(key, expected_manifest=first)
    assert revision and len(revision) == 64
    next_item = replace(theme("同一版本号的新稿"))
    assert packs.theme_pack_revision(key, expected_manifest=first) is None
    before = snapshot(root)
    changed(lambda: packs.delete_theme_pack(key, expected_revision=revision))
    assert snapshot(root) == before
    packs.undo_theme_pack_replace(key, next_item["undo_token"])
    restart(root)
    changed(lambda: packs.delete_theme_pack(key, expected_revision=revision))
    current = packs.theme_pack_revision(key, expected_manifest=first)
    assert current and current != revision
    assert packs.delete_theme_pack(key, expected_revision=current)
    changed(lambda: packs.delete_theme_pack(key, expected_revision=current))
    assert not packs.delete_theme_pack(key)


@pytest.mark.parametrize("bad", [b"[" * 5000 + b"]" * 5000, b"9" * 20000], ids=["depth", "integer"])
def test_bad_json_at_read_boundaries_does_not_break_other_themes_or_live_pack(root, bad):
    good = install(theme())["manifest"]
    bad_file = root / "damaged_pack" / "theme.json"
    bad_file.parent.mkdir()
    bad_file.write_bytes(bad)
    (root / good["id"] / packs._STATE_FILE).write_bytes(bad)
    restart(root)
    assert packs.installed_theme_packs() == [good]
    assert packs.theme_pack_load_errors()[0]["id"] == "unavailable:damaged_pack"
    assert packs.theme_pack_undo_token(good["id"]) is None
    with pytest.raises(packs.ThemePackError):
        packs.install_theme_pack_bytes(bad, "theme.json")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("theme.json", bad)
    with pytest.raises(packs.ThemePackError):
        packs.install_theme_pack_bytes(archive.getvalue(), "broken.zip")
    assert bad_file.read_bytes() == bad


@pytest.mark.parametrize("action", ["replace", "save_as"])
def test_decision_bound_to_both_contents_and_current_generation(root, action):
    old = install(theme())["manifest"]
    new = theme("夏日来信")
    token = conflict(new)["token"]
    changed(install, new, action)
    changed(install, new, None, token)
    changed(install, new, "unknown", token)
    changed(install, {**new, "description": "另一份稿"}, action, token)
    changed(install, {**new, "id": "different_id"}, action, token)
    assert packs.installed_theme_packs() == [old]
    replaced = install(new, "replace", token)
    assert replaced["outcome"] == "replaced"
    changed(install, new, action, token)
    restored = packs.undo_theme_pack_replace(old["id"], replaced["undo_token"])
    assert restored["outcome"] == "restored" and restored["manifest"] == old
    changed(install, new, action, token)  # A → B → A
    token = conflict(new)["token"]
    assert packs.delete_theme_pack(old["id"])
    changed(install, new, action, token)
    install(old)
    changed(install, new, action, token)
    assert packs.installed_theme_packs() == [old]


def test_save_as_is_valid_distinct_and_retry_safe_across_restart(root):
    old = install({**theme("风" * 32), "id": "a" * 48})["manifest"]
    incoming = {**old, "description": "同名、同版本，内容不同"}
    token = conflict(incoming)["token"]
    result = install(incoming, "save_as", token)
    copy = result["manifest"]
    assert result["outcome"] == "saved_as" and "undo_token" not in result
    assert copy["id"] != old["id"] and copy["name"] != old["name"]
    assert copy["id"] == result["delivery_report"]["checked_id"]
    assert packs.validate_theme_pack_bytes(packs.export_theme_pack(copy["id"]), "copy.zip") == copy
    assert {**copy, "id": old["id"], "name": old["name"]} == incoming
    before = snapshot(root)
    restart(root)
    again = install(incoming, "save_as", token)
    assert again["outcome"] == "unchanged" and again["manifest"] == copy
    assert snapshot(root) == before
    other = replace({**copy, "description": "手工调整过的副本"})["manifest"]
    next_copy = install(incoming, "save_as", token)["manifest"]
    assert len({old["name"], other["name"], next_copy["name"]}) == 3
    assert packs.theme_pack(other["id"]) == other
    assert packs.theme_pack(old["id"]) == old
    assert packs.delete_theme_pack(other["id"])
    assert install(incoming, "save_as", token)["manifest"] == next_copy
    assert len(packs.installed_theme_packs()) == 2


def test_restart_preserves_exactly_one_undo_and_export_never_includes_it(root):
    theme_id = install(theme())["manifest"]["id"]
    second = replace(theme("夏日来信"))
    third = replace(theme("秋日随笔"))
    token = third["undo_token"]
    before = snapshot(root)
    restarted = third["manifest"]
    restart(root)
    assert packs.theme_pack_undo_token(theme_id) == token
    assert packs.theme_pack_undo_token(theme_id, expected_manifest=restarted) == token
    assert packs.theme_pack_undo_token(theme_id, expected_manifest=second["manifest"]) is None
    assert install(restarted) == {**third, "outcome": "unchanged"}
    assert snapshot(root) == before
    with zipfile.ZipFile(io.BytesIO(packs.export_theme_pack(theme_id))) as archive:
        assert archive.namelist() == ["theme.json"]
        assert json.loads(archive.read("theme.json")) == restarted
    for rejected in (None, "", second["undo_token"]):
        changed(packs.undo_theme_pack_replace, theme_id, rejected)
    changed(packs.undo_theme_pack_replace, "another_theme", token)
    assert snapshot(root) == before
    result = packs.undo_theme_pack_replace(theme_id, token)
    assert result == {"manifest": second["manifest"], "outcome": "restored",
                      "delivery_report": {"checked_id": theme_id}}
    restart(root)
    assert packs.theme_pack(theme_id) == second["manifest"]
    assert packs.theme_pack_undo_token(theme_id) is None
    changed(packs.undo_theme_pack_replace, theme_id, token)


@pytest.mark.parametrize("operation", ["replace", "undo"])
@pytest.mark.parametrize("fault", ["stage", "swap", "rollback"])
def test_failure_keeps_the_live_theme_and_its_undo(root, monkeypatch, operation, fault):
    old = install(theme())["manifest"]
    saved = replace(theme("春天"))
    theme_id = old["id"]
    destination = root / theme_id
    before = snapshot(root)
    incoming = theme("秋日随笔")
    token = conflict(incoming)["token"]
    real_swap = os.replace
    real_write = Path.write_text

    def fail_swap(source, target):
        if Path(target) == destination and (fault == "rollback" or not Path(source).name.endswith(".backup")):
            raise OSError("simulated rename failure")
        return real_swap(source, target)

    def fail_write(path, *args, **kwargs):
        if path.name == packs._STATE_FILE:
            raise OSError("simulated undo write failure")
        return real_write(path, *args, **kwargs)

    with monkeypatch.context() as broken, pytest.raises(packs.ThemePackError) as error:
        if fault == "stage":
            broken.setattr(Path, "write_text", fail_write)
        else:
            broken.setattr(os, "replace", fail_swap)
        if operation == "undo":
            packs.undo_theme_pack_replace(theme_id, saved["undo_token"])
        else:
            install(incoming, "replace", token)
    assert error.value.code == "theme_pack_install_failed"
    assert packs.theme_pack(theme_id) == saved["manifest"]
    if fault == "rollback":
        assert not destination.exists() and (root / f".{theme_id}.backup").exists()
    restart(root)
    assert snapshot(root) == before
    assert packs.theme_pack(theme_id) == saved["manifest"]
    assert packs.theme_pack_undo_token(theme_id) == saved["undo_token"]
    assert packs.undo_theme_pack_replace(theme_id, saved["undo_token"])["manifest"] == old


def test_unreadable_manifest_is_not_treated_as_permission_to_repair(root, monkeypatch):
    old = install(theme())["manifest"]
    target = root / old["id"] / "theme.json"
    before = snapshot(root)
    real_read = Path.read_text

    def unavailable(path, *args, **kwargs):
        if path == target:
            raise PermissionError("locked by another application")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unavailable)
    with pytest.raises(packs.ThemePackError) as error:
        install(theme("夏日来信"))
    assert error.value.code == "theme_pack_install_failed"
    assert snapshot(root) == before and packs.theme_pack(old["id"]) == old


@pytest.mark.parametrize("entry", ["theme.json", packs._STATE_FILE])
def test_external_edits_cannot_reuse_undo(root, entry):
    theme_id = install(theme())["manifest"]["id"]
    result = replace(theme("夏日来信"))
    file = root / theme_id / entry
    data = json.loads(file.read_text(encoding="utf-8"))
    (data["previous"] if entry == packs._STATE_FILE else data)["name"] = "本机修改"
    file.write_text(json.dumps(data), encoding="utf-8")
    before = snapshot(root)
    assert packs.theme_pack_undo_token(theme_id) is None
    restart(root)
    assert packs.theme_pack_undo_token(theme_id) is None
    changed(packs.undo_theme_pack_replace, theme_id, result["undo_token"])
    assert snapshot(root) == before


def test_delete_also_removes_undo_and_cannot_revive_a_retained_cleanup_backup(root, monkeypatch):
    old = install(theme())["manifest"]
    backup = root / f".{old['id']}.backup"
    real_remove = packs.shutil.rmtree

    def refuse_cleanup(path, *args, **kwargs):
        if path == backup:
            raise OSError("backup busy")
        return real_remove(path, *args, **kwargs)

    with monkeypatch.context() as busy:
        busy.setattr(packs.shutil, "rmtree", refuse_cleanup)
        result = replace(theme("夏日来信"))
        assert backup.exists()
    assert packs.delete_theme_pack(old["id"])
    restart(root)
    assert list(root.iterdir()) == []
    assert packs.theme_pack(old["id"]) is None
    assert packs.theme_pack_undo_token(old["id"]) is None
    changed(packs.undo_theme_pack_replace, old["id"], result["undo_token"])


def test_two_processes_cannot_both_use_one_confirmation(root):
    old = install(theme())["manifest"]
    incoming = theme("夏日来信")
    token = conflict(incoming)["token"]
    script = """
import sys
from pathlib import Path
from visual_director import theme_packs as packs
from visual_director.component_catalog import VISUAL_SYSTEM_ORDER
packs.configure_theme_packs(Path(sys.argv[1]), reserved_ids=VISUAL_SYSTEM_ORDER)
packs.check_theme_pack_delivery = lambda value: {}
try:
    report = packs.install_theme_pack_bytes(sys.stdin.buffer.read(), "theme.json", action="replace",
                                             expected_conflict=sys.argv[2], with_report=True)
    print(report["outcome"])
except packs.ThemePackError as error:
    print(error.code)
"""

    def attempt(_):
        env = {**os.environ, "PYTHONPATH": str(Path(packs.__file__).resolve().parents[1])}
        completed = subprocess.run([sys.executable, "-c", script, str(root), token], cwd=root.parent,
                                   env=env, capture_output=True, timeout=20, check=True,
                                   input=json.dumps(incoming).encode())
        return completed.stdout.decode().strip()

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(attempt, range(2))) == ["replaced", "theme_pack_changed"]
    # The parent still has the old registry; a third stale write must not win.
    changed(install, incoming, "replace", token)
    undo = packs.theme_pack_undo_token(old["id"])
    assert undo and packs.undo_theme_pack_replace(old["id"], undo)["manifest"] == old
