"""Installation helper using only the package's Python and standard library."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/api/src"))
from visual_director.data_recovery import DataRecoveryError
from visual_director.upgrade_data import backup_upgrade_data, capture_upgrade_data, probe_running_data, verify_upgrade_data
from visual_director.workbench_address import resolve_install_address, validate_address


def installation_address(args: argparse.Namespace) -> tuple[str, str]:
    # The Windows profile, when present, owns the address across host installs.
    registered = args.profile_api_base is not None or args.profile_web_base is not None
    try:
        if args.mode == "address":
            # The old runtime state may be gone after stop. Validate the pair
            # captured before shutdown without probing a guessed default port.
            return resolve_install_address(args.install_root, args.api_base, args.web_base)
        previous = (validate_address(args.profile_api_base, args.profile_web_base) if registered
                    else resolve_install_address(args.install_root))
        requested = validate_address(args.api_base, args.web_base) if args.api_base or args.web_base else previous
    except ValueError as exc:
        raise DataRecoveryError("invalid_workbench_address", "工作台地址无效，请检查本地安装记录或指定的地址。") from exc
    if previous != requested and (registered or (args.install_root / "install.json").is_file()
                                  or (args.install_root / "runtime/runtime.json").is_file()):
        # A new port cannot prove that an old service has stopped writing.
        running = probe_running_data(previous[0])
        target = args.target_data_root or args.install_root / "data"
        if running and Path(running["root"]).resolve() == target.resolve():
            raise DataRecoveryError("upgrade_address_in_use", "切换端口前，请先停止当前安装的工作台。",
                                    details={"action": "stop_current_workbench"})
    return requested


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["capture", "verify", "address"])
    parser.add_argument("--install-root", required=True, type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--api-base")
    parser.add_argument("--web-base")
    parser.add_argument("--profile-api-base")
    parser.add_argument("--profile-web-base")
    parser.add_argument("--candidate", action="append", default=[], type=Path)
    parser.add_argument("--target-data-root", type=Path)
    args = parser.parse_args()
    if args.mode != "address" and args.snapshot is None:
        parser.error("--snapshot is required for capture and verify")
    try:
        if args.mode in {"address", "capture"}:
            api_base, web_base = installation_address(args)
            if args.mode == "address":
                print(json.dumps({"api_base": api_base, "web_base": web_base}))
                return 0
            # The working directory is not evidence of dataset ownership.
            result = capture_upgrade_data(args.install_root, running=probe_running_data(api_base),
                                          candidates=tuple(args.candidate), target_data_root=args.target_data_root)
            result = backup_upgrade_data(result)
            args.snapshot.parent.mkdir(parents=True, exist_ok=True)
            args.snapshot.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            result = {"captured": True, "task_count": result["before"]["task_count"],
                      "api_base": api_base, "web_base": web_base,
                      "migration_candidates": result["migration_candidates"], "warnings": result["warnings"]}
        else:
            baseline = json.loads(args.snapshot.read_text(encoding="utf-8"))
            result = verify_upgrade_data(baseline, args.install_root)
        print(json.dumps({"ok": True, "data_continuity": result}, ensure_ascii=False))
        return 0
    except DataRecoveryError as exc:
        print(json.dumps({"ok": False, "next_action": exc.details.get("action", "review_data_migration"), "error": {
            "code": exc.code, "message": exc.message, "details": exc.details}}, ensure_ascii=False))
        return 2
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"ok": False, "error": {"code": "upgrade_data_check_failed", "message": type(exc).__name__}}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
