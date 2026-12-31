"""Shared standard-library components for disposable installation packages."""
from pathlib import Path
import shutil


def copy_install_checks(source: Path) -> None:
    repo = Path(__file__).resolve().parents[3]
    shutil.copy2(repo / "scripts/check-upgrade-data.py", source / "scripts")
    package = source / "apps/api/src/visual_director"
    package.mkdir(parents=True, exist_ok=True)
    for name in ("__init__.py", "data_recovery.py", "upgrade_data.py", "workbench_address.py"):
        shutil.copy2(repo / "apps/api/src/visual_director" / name, package)
