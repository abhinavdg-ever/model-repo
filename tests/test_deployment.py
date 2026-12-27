"""Deployment versions (common/db/deployment.py, the same file in review-ui)."""
from __future__ import annotations

from pathlib import Path

from common.db import deployment as d

REPO = Path(__file__).resolve().parents[1]


def test_latest_is_the_highest_version_not_excluded():
    assert d.choose(["1.0", "1.10", "1.9"]) == "1.10"
    assert d.choose(["1.0", "1.1"], "1.0") == "1.0"
    assert d.choose(["1.0", "1.1"], "2.0") == "1.1"            # a version the chart lacks: its latest
    assert d.choose(["1.0", "1.1"], exclude=["1.1"]) == "1.0"
    assert d.choose(["1.0", "1.1"], "1.1", exclude=["1.1"]) == "1.0"
    assert d.choose(["1.0"], exclude=["1.0"]) is None


def test_versions_of_a_chart():
    assert d.available({}) == ["1.0"]
    assert d.available({"deployment": "1.2", "deployments": ["1.0", "1.2"]}) == ["1.0", "1.2"]
    assert d.archived_id("page-5", "1.0") == "page-5@1.0" and d.is_archived("page-5@1.0")
    assert not d.is_archived("page-5")


def test_the_review_ui_copy_is_the_same_file():
    core = (REPO / "core-pipeline/common/db/deployment.py").read_bytes()
    assert (REPO / "review-ui/backend/app/store/cosmos/deployment.py").read_bytes() == core
