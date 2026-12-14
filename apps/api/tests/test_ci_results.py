"""CI can receive exit code zero even when the browser tests never ran."""

from pathlib import Path
import runpy
import xml.etree.ElementTree as ET

import pytest


checks = runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts/check_ci_results.py"))


@pytest.mark.parametrize("suite", ["api", "node"])
def test_skipping_one_required_case_fails_even_if_another_in_the_same_module_passes(tmp_path, suite):
    path = tmp_path / "report.xml"
    report = ET.Element("testsuite")
    modules = sorted(checks["REQUIRED"]) if suite == "api" else ["test"]
    for name in modules:
        ET.SubElement(report, "testcase", classname="tests." + name, name="completed")
    if suite == "api":
        platform = ET.SubElement(report, "testcase", classname="test_install_scripts", name="windows_only")
        ET.SubElement(platform, "skipped")
    ET.ElementTree(report).write(path)
    checks["verify"](suite, [path])

    missing = ET.SubElement(report, "testcase", classname=modules[0], name="missing_browser")
    ET.SubElement(missing, "skipped")
    ET.ElementTree(report).write(path)
    with pytest.raises(SystemExit, match="missing_browser"):
        checks["verify"](suite, [path])


@pytest.mark.parametrize("suite", ["api", "node"])
def test_empty_report_cannot_certify_a_run(tmp_path, suite):
    path = tmp_path / "empty.xml"
    ET.ElementTree(ET.Element("testsuites")).write(path)
    with pytest.raises(SystemExit, match="missing"):
        checks["verify"](suite, [path])
