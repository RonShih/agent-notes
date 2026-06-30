"""UC2 attachments: the type gate, the report-prompt file branch, and poll() routing of
document messages (no network)."""
import pytest

from agentnotes.ingest.telegram import _accepted_doc
from agentnotes.pipeline import _report_prompt
from conftest import make_update


@pytest.mark.parametrize("document, accepted", [
    ({"mime_type": "application/pdf"}, True),
    ({"mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}, True),
    ({"mime_type": "application/octet-stream", "file_name": "paper.PDF"}, True),
    ({"file_name": "notes.txt"}, True),
    ({"file_name": "readme.md"}, True),
    ({"mime_type": "image/png", "file_name": "x.png"}, False),
    ({"mime_type": "application/zip", "file_name": "a.zip"}, False),
    ({}, False),
])
def test_accepted_doc(document, accepted):
    assert _accepted_doc(document) is accepted


def test_report_prompt_file_branch():
    fp = _report_prompt(__import__("pathlib").Path("/tmp/report.md"), "(AgentNote) PhD study",
                        file_path="/tmp/dl/thesis.pdf", file_title="thesis.pdf")
    assert "--type file" in fp
    assert "/tmp/dl/thesis.pdf" in fp
    assert '--title "thesis.pdf"' in fp
    assert "-s SRC" in fp           # scoping rule preserved
    assert "None" not in fp


def test_report_prompt_url_branch():
    up = _report_prompt(__import__("pathlib").Path("/tmp/report.md"), "(AgentNote) AI agent",
                        url="https://youtu.be/abc")
    assert "https://youtu.be/abc" in up
    assert "--type file" not in up


# ---- poll() routing of document messages ----

def _doc(**over):
    d = {"file_id": "F", "file_unique_id": "U", "file_name": "thesis.pdf",
         "mime_type": "application/pdf", "file_size": 1000}
    d.update(over)
    return d


def test_accepted_pdf_yields_one_file_job(registry, poll_once):
    jobs, calls = poll_once(registry, make_update(caption="#phd", document=_doc()))
    assert len(jobs) == 1
    j = jobs[0]
    assert j.url == "" and j.file_path and j.file_name == "thesis.pdf" and j.topic == "phd"
    assert calls["downloads"] == 1


def test_captionless_pdf_asks_for_topic_not_a_link(registry, poll_once):
    jobs, calls = poll_once(registry, make_update(document=_doc(file_size=None)))
    assert jobs == []
    assert calls["downloads"] == 0  # topic checked before download
    assert calls["replies"] and "topic" in calls["replies"][0] and "http/https" not in calls["replies"][0]


def test_unsupported_type_rejected(registry, poll_once):
    jobs, calls = poll_once(registry, make_update(
        caption="#phd", document=_doc(file_name="pic.png", mime_type="image/png")))
    assert jobs == [] and calls["downloads"] == 0
    assert calls["replies"] and "看不懂" in calls["replies"][0]


def test_oversized_file_rejected_without_download(registry, poll_once):
    jobs, calls = poll_once(registry, make_update(
        caption="#phd", document=_doc(file_size=25 * 1024 * 1024)))
    assert jobs == [] and calls["downloads"] == 0
    assert calls["replies"] and "太大" in calls["replies"][0]
