"""Telegram poll() URL routing (no network), via the poll_once driver."""
from conftest import make_update


def test_url_with_topic_yields_one_job(registry, poll_once):
    jobs, calls = poll_once(registry, make_update(text="#phd https://youtu.be/x"))
    assert len(jobs) == 1
    j = jobs[0]
    assert (j.url == "https://youtu.be/x" and j.topic == "phd"
            and j.force is False and j.file_path is None and j.command is None)
    assert calls["commits"] == [8]  # update_id 7 -> offset 8


def test_force_flag(registry, poll_once):
    jobs, _ = poll_once(registry, make_update(text="#phd #force https://youtu.be/x"))
    assert len(jobs) == 1 and jobs[0].force is True


def test_multiple_urls_yield_multiple_jobs(registry, poll_once):
    jobs, _ = poll_once(registry, make_update(text="#phd https://youtu.be/a https://youtu.be/b"))
    assert {j.url for j in jobs} == {"https://youtu.be/a", "https://youtu.be/b"}


def test_missing_topic_replies_menu_no_job(registry, poll_once):
    jobs, calls = poll_once(registry, make_update(text="https://youtu.be/x"))
    assert jobs == []
    assert calls["replies"] and "topic" in calls["replies"][0]
    assert calls["commits"] == [8]


def test_ambiguous_topic_replies_no_job(registry, poll_once):
    jobs, calls = poll_once(registry, make_update(text="#ai #phd https://youtu.be/x"))
    assert jobs == []
    assert calls["replies"] and "只標一個" in calls["replies"][0]


def test_non_allowed_chat_is_ignored(registry, poll_once):
    jobs, calls = poll_once(registry, make_update(text="#phd https://youtu.be/x"),
                            allowed=frozenset({999}))
    assert jobs == [] and calls["replies"] == []
    assert calls["commits"] == [8]


def test_plain_text_replies_menu(registry, poll_once):
    jobs, calls = poll_once(registry, make_update(text="#phd hello there"))
    assert jobs == [] and calls["replies"]


def test_update_without_message_is_skipped(registry, poll_once):
    jobs, calls = poll_once(registry, {"update_id": 7})
    assert jobs == [] and calls["replies"] == [] and calls["commits"] == [8]
