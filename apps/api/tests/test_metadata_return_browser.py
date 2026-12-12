"""Publication fields are independent of the body guard and task version."""

import pytest

from test_editor_return_browser import NOTICE, other_editor, return_to
from test_freeze_browser import (
    _draft,
    _edit_metadata,
    _hold_first_metadata_save,
    publication_page,  # noqa: F401 - isolated server and Chromium
)


def change_author(peer, url):
    author, _, _ = _edit_metadata(peer)
    with peer.expect_response(url + "/publication-draft") as saved:
        author.fill("另一端")
    assert saved.value.ok, saved.value.text()
    return saved.value.json()["metadata"]


def test_old_initial_delivery_response_cannot_reopen_finalized_article(publication_page):
    page, pw, url = publication_page
    held = []

    def delay_first_read(route):
        held.append((route, route.fetch()))

    # The editor reads readiness, not the frozen revision list. Delay that
    # initial response until another tab has already frozen the article.
    page.route(url + "/publication-readiness", delay_first_read, times=1)
    page.reload(wait_until="domcontentloaded")
    pw.expect(page.locator(".working-copy-button")).to_be_enabled()
    peer = other_editor(page)
    with peer.expect_response(url + "/publication-revisions") as frozen:
        peer.get_by_role("button", name="保存最终版本", exact=True).click()
    assert frozen.value.ok
    return_to(page)
    pw.expect(page.locator("#publication-console")).to_be_visible()
    (route, old), = held
    route.fulfill(response=old)
    page.wait_for_load_state("networkidle")
    pw.expect(page.locator("#publication-console")).to_be_visible()
    pw.expect(page.locator(".editor-workbench")).to_have_count(0)


def test_clean_return_updates_open_fields_and_next_save_baseline(publication_page):
    page, pw, url = publication_page
    author, digest, _ = _edit_metadata(page)
    before = page.request.get(url).json()
    remote = change_author(other_editor(page), url)
    after = page.request.get(url).json()
    assert before["task"]["version"] == after["task"]["version"]
    assert before["delivery_guard"] == after["delivery_guard"]

    return_to(page)
    pw.expect(author).to_be_visible()
    pw.expect(author).to_have_value(remote["author"])
    with page.expect_response(url + "/publication-draft") as saved:
        digest.fill("接着编辑摘要")
    assert saved.value.ok, saved.value.text()
    assert saved.value.request.post_data_json["expected_metadata"] == remote
    assert _draft(page, url) == dict(remote, digest="接着编辑摘要")


@pytest.mark.parametrize("revert_while_saving", [False, True], ids=["typed", "back-to-original"])
def test_return_keeps_pending_fields_and_does_not_rebase_a_late_patch(publication_page, revert_while_saving):
    page, pw, url = publication_page
    peer = other_editor(page)
    original = _draft(page, url)
    author, digest, _ = _edit_metadata(page)
    held, writes = _hold_first_metadata_save(page, url)
    with page.expect_request(url + "/publication-draft"):
        digest.fill("本地摘要")
    if revert_while_saving:
        # Even if the visible fields match the baseline, a write is still pending.
        digest.fill(original["digest"])
    local_digest = original["digest"] if revert_while_saving else "本地摘要"
    remote = change_author(peer, url)

    return_to(page)
    pw.expect(page.locator(NOTICE)).to_contain_text("已保留")
    pw.expect(author).to_have_value(original["author"])
    pw.expect(digest).to_have_value(local_digest)
    assert writes == [dict(original, digest="本地摘要", expected_metadata=original)]

    with page.expect_response(url + "/publication-draft") as stale:
        held[0].continue_()
    assert stale.value.status == 409
    pw.expect(page.locator(".autosave-conflict")).to_be_visible()
    pw.expect(digest).to_have_value(local_digest)
    assert _draft(page, url) == remote
