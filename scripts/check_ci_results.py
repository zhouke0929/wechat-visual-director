"""Reject green-but-empty test runs and skipped workbench checks in CI."""

import argparse
from pathlib import Path
import xml.etree.ElementTree as ET


API_TESTS = Path(__file__).resolve().parents[1] / "apps/api/tests"
# Browser coverage includes older tests that predate the *_browser suffix.
# These journeys also pin the v1 compatibility and cross-client handoff gates.
REQUIRED = {p.stem for p in API_TESTS.glob("test_*_browser.py")} | {
    "test_inline_blur_browser", "test_freeze_browser", "test_handoff_journey_browser",
    "test_theme_import_browser", "test_logic_path_pilot", "test_plain_lists_pilot",
    "test_reference_theme", "test_theme_contour_drawings", "test_theme_delivery",
    "test_theme_review_geometry", "test_theme_v1_contract", "test_theme_v1_journey",
    "test_retired_theme_journey", "test_theme_inheritance", "test_theme_install_gate",
    "test_theme_pack_conflicts", "test_theme_replace_journey", "test_theme_import_cli",
    "test_render_change_scope", "test_browser_server",
    "test_light_edit_rules", "test_light_edit_workflow", "test_cli_light_edits",
    "test_article_images", "test_source_compatibility",
    "test_source_asset_retry", "test_source_import_workflow", "test_embedded_clipboard",
    "test_wechat_clipboard", "test_wechat_upload_recovery",
}


def verify(suite: str, reports: list[Path]) -> str:
    seen: set[str] = set()
    failures = []
    passed = 0
    for report in reports:
        for case in ET.parse(report).iter("testcase"):
            module = next((part for part in case.get("classname", "").split(".")
                           if part.startswith("test_")), "")
            if suite == "api" and module not in REQUIRED:
                continue  # Platform-specific installer checks can legitimately skip.
            if any(case.find(tag) is not None for tag in ("skipped", "failure", "error")):
                failures.append(f"{module}::{case.get('name')}")
            else:
                seen.add(module)
                passed += 1
    if suite == "api":
        failures.extend(f"not run: {name}" for name in sorted(REQUIRED - seen))
    if failures or not passed:
        raise SystemExit(f"{suite}: missing, skipped or failed checks: " + (", ".join(failures) or "empty suite"))
    return f"{suite}: {passed} required tests passed, none skipped"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=["node", "api"])
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    print(verify(args.suite, args.reports))
