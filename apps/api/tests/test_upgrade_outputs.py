"""A surviving task id alone does not mean that its layout still works."""
import shutil
import sqlite3
from contextlib import closing

import pytest

from test_article_images import illustrated  # noqa: F401
from visual_director.data_recovery import DataRecoveryError
from visual_director.upgrade_data import capture_upgrade_data, verify_upgrade_data


def test_upgrade_checks_accessible_articles_and_frozen_outputs(illustrated, tmp_path):
    client, _, _, _, _, freeze = illustrated
    assert freeze().status_code == 201
    source = client.app.state.repository
    install = tmp_path / "installed"
    data = install / "data"
    data.mkdir(parents=True)
    for directory in (source.image_asset_dir, source.publication_asset_dir):
        shutil.copytree(directory, data / directory.name)
    with closing(sqlite3.connect(data / "visual-director.db")) as db:
        source.connection.backup(db)
        before = capture_upgrade_data(install)
        assert verify_upgrade_data(before, install)["preserved"]
        for mutation in (
            "DELETE FROM plans",
            "UPDATE plans SET plan_json = '{}'",
            "DELETE FROM artifacts",
            "DELETE FROM image_candidates",
            "UPDATE publication_revisions SET frozen_html = ''",
            "DELETE FROM publication_assets",
        ):
            db.execute(mutation)
            db.commit()
            with pytest.raises(DataRecoveryError):
                verify_upgrade_data(before, install)
            source.connection.backup(db)
