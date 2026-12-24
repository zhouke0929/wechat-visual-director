"""Competing local services must not overwrite newer cover work or freeze an obsolete plan."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from visual_director.repository import PublicationLockedError, Repository, VersionConflictError


@pytest.fixture
def editors(tmp_path):
    path = str(tmp_path / "test.db")
    author, worker = Repository(path), Repository(path)
    try:
        task, _ = author.create_task(
            account_id="test", title="观察", article_type="viewpoint_trend",
            markdown="门上有横纹。", source_hash="test", normalized_markdown="门上有横纹。",
            normalized_hash="test", input_summary={},
        )
        task = author.save_first_plan(task["id"], task["version"], {"plan_index": 1}, "<p>观察</p>")
        yield author, worker, task["id"], task["selected_plan_id"]
    finally:
        author.connection.close()
        worker.connection.close()


def add(repo, task, plan, guard=None):
    return repo.add_cover_candidate(
        task_id=task, plan_id=plan, source_type="host_generated", source_resource_id=None,
        provider="test", model="test", provider_prompt="test", content=b"test", content_type="image/png",
        extension=".png", width=1080, height=864, latency_ms=1, machine_checks={}, before_insert=guard,
    )


def test_two_returns_for_one_request_store_exactly_one_file_and_event(editors):
    client, worker, task, plan = editors
    start = Barrier(2)

    def complete(repo):
        def guard():
            if repo.list_cover_candidates(task, plan):
                raise VersionConflictError("stale request")
        start.wait(timeout=5)
        try:
            return add(repo, task, plan, guard)["candidate_index"]
        except VersionConflictError:
            return 0

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(complete, (client, worker))) == [0, 1]
    assert len(list(client.image_asset_dir.iterdir())) == 1
    assert sum(e["event_type"] == "cover_candidate_added" for e in client.list_audit_events(task)) == 1
    assert add(worker, task, plan)["candidate_index"] == 2  # A subsequent intentional variation is legal.


def test_late_result_and_concept_update_cannot_change_a_frozen_task(editors):
    client, worker, task, plan = editors
    with client.connection:
        client.connection.execute("UPDATE tasks SET active_publication_revision_id='frozen' WHERE id=?", (task,))
    with pytest.raises(PublicationLockedError):
        add(worker, task, plan)
    with pytest.raises(PublicationLockedError):
        worker.save_cover_concept(task, plan, expected_plan_revision=1, expected_content_revision=0, concept={})
    assert not list(client.image_asset_dir.iterdir())
    assert client.list_cover_candidates(task, plan) == []
    assert client.get_plan(task, plan)["revision"] == 1


def test_concept_revision_noop_and_overlapping_body_save_do_not_rerender_or_lose_work(editors):
    client, worker, task, plan = editors
    before = client.get_plan(task, plan)
    add(client, task, plan)
    concept = {"scene": "一块带横纹的木门", "source_refs": [{"block_id": "block-001", "quote": "门上有横纹"}]}
    def save(rev, content_rev=0):
        return client.save_cover_concept(task, plan, expected_plan_revision=rev,
                                         expected_content_revision=content_rev, concept=concept)
    after = save(1)
    assert after["revision"] == after["cover_concept_revision"] == 2
    assert after["undo_stack"] == [1]
    assert after["preview_artifact_id"] == before["preview_artifact_id"]
    assert worker.get_artifact(after["preview_artifact_id"]) == "<p>观察</p>"
    assert save(2) == after
    assert len(worker.list_plan_revisions(task, plan)) == 2
    assert len(worker.list_cover_candidates(task, plan)) == 1
    with pytest.raises(VersionConflictError):
        save(1)

    # The body was rendered from revision 1 while the author changed only the scene.
    worker.save_content_edit_and_refresh_previews(
        task_id=task, expected_revision=0, title="近看", block_updates={}, light_edits=[],
        rendered_plans=[(plan, before, "<p>近看</p>")], operator_id="test",
    )
    refreshed = client.get_plan(task, plan)
    assert refreshed["cover_concept"] == concept
    assert refreshed["revision"] == refreshed["cover_concept_revision"] == 2
    assert client.get_artifact(refreshed["preview_artifact_id"]) == "<p>近看</p>"
    with pytest.raises(VersionConflictError):
        save(2, content_rev=0)
    assert save(2, content_rev=1) == refreshed


def test_restoring_an_old_direction_gets_a_fresh_identity(editors):
    client, worker, task, plan = editors
    original = worker.get_plan(task, plan)
    client.save_cover_concept(task, plan, expected_plan_revision=1, expected_content_revision=0,
                              concept={"scene": "一扇木门", "source_refs": []})
    def restore(rev):
        return worker.save_plan_revision(task_id=task, plan_id=plan, plan={**original, "revision": rev},
                                         html_document="<p>观察</p>", change_reason="undo",
                                         event_type="undo", event_payload={})
    with pytest.raises(VersionConflictError):
        restore(2)
    restored = restore(3)
    assert "cover_concept" not in restored
    assert restored["cover_concept_revision"] == 3


def test_stale_freeze_snapshot_does_not_win_after_concept_change(editors):
    client, worker, task, plan = editors
    previous = worker.get_task(task)
    client.save_cover_concept(task, plan, expected_plan_revision=1, expected_content_revision=0,
                              concept={"scene": "一扇木门", "source_refs": []})
    with pytest.raises(VersionConflictError):
        worker.create_publication_revision(
            task_id=task, expected_task_version=previous["version"], expected_content_revision=0,
            idempotency_key="freeze", request_hash="hash", assets=[],
            revision={"id": "not-saved", "plan_id": plan, "plan_revision": 1},
        )
    assert worker.get_task(task)["active_publication_revision_id"] is None
    assert not list(worker.publication_asset_dir.iterdir())
