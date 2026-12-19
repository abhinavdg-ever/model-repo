"""2026-12-19 (user: "Irrespective of Blank Junk - Show the Member or whatever ... Dont skip anything except for
Blank"): the extraction stages skip only blank (and duplicate) pages."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))


def test_only_blank_and_duplicate_skip_extraction():
    from apps.worker.stages._support import BJ_EXCLUDE, EXTRACT_SKIP
    from modules.member.stage import EXTRACT_ONLY_FLAGS

    assert EXTRACT_SKIP == {"blank", "duplicate"} and "junk" in BJ_EXCLUDE
    assert EXTRACT_ONLY_FLAGS == {"blank"}
    src = (Path(__file__).resolve().parents[1] / "core-pipeline" / "modules" / "dos" / "stage.py").read_text(
        encoding="utf-8")
    assert "BJ_EXCLUDE" not in src and "EXTRACT_SKIP" in src
