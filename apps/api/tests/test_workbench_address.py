"""Persistent CLI: install address, process ownership and recovery after a slow start."""

import json
import os
import subprocess

import pytest

from visual_director import cli
from visual_director.local_state import write_json
from visual_director.workbench_address import resolve_install_address, validate_address


WEB = "http://127.0.0.1:53241"
API = WEB + "/api/v1"
OTHER = "http://127.0.0.1:53242"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    root = tmp_path / "安装 1"
    root.mkdir()
    monkeypatch.setenv("VISUAL_DIRECTOR_INSTALL_ROOT", str(root))
    monkeypatch.setenv("VISUAL_DIRECTOR_HOME", str(root / "runtime"))
    monkeypatch.setenv("VISUAL_DIRECTOR_DATA_ROOT", str(root / "data"))
    monkeypatch.setenv("VISUAL_DIRECTOR_DB", str(root / "data/visual-director.db"))
    monkeypatch.delenv("VISUAL_DIRECTOR_API_BASE", raising=False)
    monkeypatch.delenv("VISUAL_DIRECTOR_WEB_BASE", raising=False)
    write_json(root / "install.json", {"api_base": API, "web_base": WEB})
    return root


def record():
    write_json(cli._runtime_state_path(), {"api_base": API, "web_base": WEB, "processes": {"api": 1234}})


def command(port=53241, log=None):
    log = log or cli._runtime_home() / "logs/api.log"
    return f'python -m visual_director.service_host --host 127.0.0.1 --port {port} --log-file "{log}"'


def test_bare_commands_share_installed_address(installed, monkeypatch):
    for argv in (["doctor"], ["serve"], ["task", "list"]):
        args = cli.build_parser().parse_args(argv)
        assert (args.api_base, args.web_base) == (API, WEB)
    assert cli._connection_address(None, OTHER + "/") == (OTHER + "/api/v1", OTHER)
    monkeypatch.setenv("VISUAL_DIRECTOR_WEB_BASE", OTHER)
    assert cli._connection_address() == (OTHER + "/api/v1", OTHER)


def test_address_priority_and_legacy_runtime(installed):
    record()
    write_json(installed / "install.json", {"web_base": OTHER, "api_base": OTHER + "/api/v1"})
    assert resolve_install_address(installed)[1] == OTHER
    write_json(installed / "install.json", {"version": "previous"})
    assert resolve_install_address(installed) == (API, WEB)
    cli._runtime_state_path().unlink()
    assert resolve_install_address(installed)[1] == cli.DEFAULT_WEB_BASE


@pytest.mark.parametrize("web", [
    "https://example.com", "http://user@127.0.0.1", "http://localhost:65536",
    "http://127.0.0.1:0", WEB + "/path", WEB + "?debug", WEB + "#a", "", 1,
])
def test_corrupt_manifest_never_probes_a_fallback(installed, web, monkeypatch, capsys):
    write_json(installed / "install.json", {"api_base": API, "web_base": web})
    monkeypatch.setattr(cli, "_probe_json", lambda *a, **kw: pytest.fail("unexpected probe"))
    assert cli.run(["doctor", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_workbench_address"


def test_same_local_origin_required():
    assert validate_address(API + "/", None) == (API, WEB)
    with pytest.raises(ValueError):
        validate_address(API, OTHER)
    with pytest.raises(ValueError):
        validate_address(WEB, None)


def test_running_install_rejects_port_switch_before_probing(installed, monkeypatch):
    record()
    before = cli._runtime_state_path().read_bytes()
    monkeypatch.setattr(cli, "_process_command_line", lambda pid: command())
    monkeypatch.setattr(cli, "_probe_json", lambda *a, **kw: pytest.fail("unexpected probe"))
    with pytest.raises(cli.CliError) as error:
        cli._ensure_services(OTHER + "/api/v1", OTHER)
    assert error.value.code == "runtime_address_conflict"
    assert cli._runtime_state_path().read_bytes() == before


@pytest.mark.parametrize("wrong_port", [True, False])
def test_stop_cannot_kill_another_installation(installed, monkeypatch, wrong_port):
    record()
    foreign = command(port=53242) if wrong_port else command(log=installed / "other/logs/api.log")
    monkeypatch.setattr(cli, "_process_command_line", lambda pid: foreign)
    monkeypatch.setattr(cli, "_terminate_process_tree", lambda pid: pytest.fail("wrong service"))
    result, code = cli._stop_services()
    assert code == 6
    assert result["refused"]["api"] == {"pid": 1234, "reason": "process_identity_mismatch"}
    assert cli._read_runtime_state()["processes"]["api"] == 1234


def test_serve_and_stop_are_mutually_exclusive(installed):
    with cli._runtime_lock():
        with pytest.raises(cli.CliError) as start:
            cli._ensure_services(API, WEB)
        with pytest.raises(cli.CliError) as stop:
            cli._stop_services()
        assert start.value.code == stop.value.code == "runtime_busy"
    assert cli._stop_services()[1] == 0


def test_timeout_leaves_a_stoppable_process(installed, monkeypatch):
    def no_listener(*args, **kwargs):
        raise ConnectionRefusedError

    monkeypatch.setattr(cli, "_probe_json", lambda *a, **kw: None)
    monkeypatch.setattr(cli.socket, "create_connection", no_listener)
    monkeypatch.setattr(cli, "_spawn_detached", lambda *a, **kw: 1234)
    with pytest.raises(cli.CliError) as error:
        cli._ensure_services(API, WEB, timeout=0)
    assert error.value.code == "service_start_timeout"
    monkeypatch.setattr(cli, "_process_command_line", lambda pid: command())
    monkeypatch.setattr(cli, "_terminate_process_tree", lambda pid: (pid == 1234, ""))
    result, code = cli._stop_services()
    assert code == 0 and result["stopped"] == {"api": 1234}
    assert not cli._runtime_state_path().exists()
    assert cli._connection_address() == (API, WEB)


def test_inconclusive_process_query_protects_runtime_record(installed, monkeypatch):
    record()
    original = cli._runtime_state_path().read_bytes()

    def inaccessible(*args, **kwargs):
        raise PermissionError

    monkeypatch.setattr(cli, "_read_process_command", inaccessible)
    monkeypatch.setattr(cli, "_terminate_process_tree", lambda pid: pytest.fail("unverified PID"))
    monkeypatch.setattr(cli, "_probe_json", lambda *a, **kw: pytest.fail("unexpected probe"))
    for action in (cli._stop_services, lambda: cli._ensure_services(OTHER + "/api/v1", OTHER)):
        with pytest.raises(cli.CliError) as exc:
            action()
        assert exc.value.code == "runtime_unknown"
        assert cli._runtime_state_path().read_bytes() == original


def test_process_missing_and_process_unreadable_are_distinct(installed, monkeypatch):
    if os.name == "nt":
        for status, value in ((1, ""), (0, ""), (0, "ABSENT")):
            monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], status, value))
            if value == "ABSENT":
                assert cli._process_command_line(1234) is None
            else:
                with pytest.raises(cli.CliError, match="无法核对"):
                    cli._process_command_line(1234)
    else:
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 1, ""))
        monkeypatch.setattr(os, "kill", lambda pid, signal: None)
        with pytest.raises(cli.CliError, match="无法核对"):
            cli._process_command_line(99999999)


def test_old_web_launcher_is_not_proof_of_ownership(installed):
    assert not cli._matches_recorded_service("web", "pnpm dev -p 3000", {})
    assert not cli._matches_recorded_service("api", "uvicorn visual_director.main:app --port 53241", {})
    assert cli._matches_recorded_service("api", command(), {"api_base": API, "web_base": OTHER})
