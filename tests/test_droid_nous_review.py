"""Offline verification that the advisory review never changes providers."""

import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import pytest

source = Path(__file__).resolve().parents[1] / "scripts" / "droid_nous_review.py"
spec = importlib.util.spec_from_file_location("cashew_droid_nous_test", source)
assert spec and spec.loader
reviewer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reviewer)

REPO = "owner/repo"
HEAD = "a" * 40
BASE = "b" * 40
PATCH = [{"path": "src.py", "patch": "+not actually executed"}]
PACKET = {"number": "1", "head": HEAD, "base": BASE, "patches": PATCH, "total_files": 1}


def pr(head=HEAD):
    return {
        "state": "open",
        "draft": False,
        "changed_files": 1,
        "user": {"login": "owner"},
        "head": {"sha": head, "repo": {"full_name": REPO}},
        "base": {"sha": BASE},
    }


def test_both_passes_target_nous_and_have_no_tools():
    with patch.object(
        reviewer,
        "request",
        return_value={"choices": [{"message": {"content": '{"findings":[]}'}}]},
    ) as api:
        assert reviewer.review(PACKET, "fake") == []
    assert api.call_count == 2
    for call in api.call_args_list:
        url, key, payload = call.args
        assert url == reviewer.NOUS_URL and key == "fake"
        assert payload["model"] == reviewer.MODEL
        assert "tools" not in payload
        assert payload["messages"][0]["role"] == "system"


def test_missing_or_rejected_key_fails_without_fallback():
    with patch.object(
        reviewer, "request", side_effect=OSError("provider rejected")
    ) as api:
        with pytest.raises(ValueError, match="NOUS_API_KEY"):
            reviewer.review(PACKET, "")
        api.assert_not_called()
        with pytest.raises(OSError, match="provider rejected"):
            reviewer.review(PACKET, "fake")
        assert api.call_count == 1
        assert api.call_args.args[0] == reviewer.NOUS_URL


def test_collect_rejects_stale_or_incomplete_patches():
    with patch.object(reviewer, "github", side_effect=[pr(), [], pr()]):
        with pytest.raises(ValueError, match="incomplete"):
            reviewer.collect(REPO, "1", HEAD, "fake")
    files = [{"filename": "src.py", "patch": "+text"}]
    with patch.object(reviewer, "github", side_effect=[pr(), files, pr("c" * 40)]):
        with pytest.raises(ValueError, match="changed"):
            reviewer.collect(REPO, "1", HEAD, "fake")


def test_review_rejects_a_finding_outside_the_supplied_patch():
    invalid = json.dumps({"findings": [{"path": "outside.py", "summary": "finding"}]})
    with pytest.raises(ValueError, match="invalid finding"):
        reviewer.findings(invalid, {"src.py"})


def test_publisher_never_writes_on_stale_head_and_only_submits_advisory():
    with patch.object(reviewer, "github", return_value=pr("c" * 40)) as api:
        with pytest.raises(ValueError, match="reviewed revision"):
            reviewer.publish(REPO, PACKET, [], "fake")
        assert api.call_count == 1
    items = [{"path": "src.py", "summary": "A defensive check is missing, @ignored."}]
    with patch.object(reviewer, "github", return_value=pr()) as api:
        reviewer.publish(REPO, PACKET, items, "fake")
        assert api.call_count == 2
        assert api.call_args.args[1] == "pulls/1/reviews"
        submission = api.call_args.args[3]
        assert submission["event"] == "COMMENT"
        assert submission["commit_id"] == HEAD
        assert "@ignored" not in submission["body"]


def test_collect_checks_event_head_and_bounds_text():
    with patch.object(reviewer, "github", return_value=pr()) as api:
        with pytest.raises(ValueError, match="ineligible"):
            reviewer.collect(REPO, "1", "1" * 40, "fake")
        assert api.call_count == 1
    large = [{"filename": "src.py", "patch": "a" * reviewer.MAX_PATCH_BYTES}]
    with patch.object(reviewer, "github", side_effect=[pr(), large, pr()]):
        with pytest.raises(ValueError, match="budget"):
            reviewer.collect(REPO, "1", HEAD, "fake")


def test_redirects_are_not_followed():
    assert (
        reviewer.NoRedirect().redirect_request(
            None, None, 302, None, {}, "https://elsewhere.invalid"
        )
        is None
    )
