"""2026-12-08 (user: "Not able to understand a log"): log lines in ASCII; a 'done' line that names
the next stage."""
from __future__ import annotations

import logging

from common.logging_setup import ascii_punctuation


def test_log_lines_are_ascii():
    assert ascii_punctuation("done — next → page ≥ 0.90 · ok") == "done - next -> page >= 0.90 - ok"
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "starting (12 of 15) — forced", None, None)
    from common.logging_setup import _ChartAwareFormatter

    assert "—" not in _ChartAwareFormatter("%(message)s").format(record)


def test_done_message_names_the_next_stage():
    from apps.worker.runner import STAGE_CHAIN, done_message

    dos = next(i for i, e in enumerate(STAGE_CHAIN, start=1) if e[0] == "dos_extract")
    progress = {"stages": [{"stage": "blank_junk", "pass_no": 2, "complete": False, "total": 50, "done": 48, "failed": 0},
                           {"stage": "dos_extract", "pass_no": 1, "complete": True, "total": 50, "done": 50, "failed": 0}]}
    line = done_message(progress, STAGE_CHAIN, dos)
    assert line.startswith("done - next: LLM: Page Type (low confidence)")
    assert "Blank/Junk: 2 of 50 page(s) not finished" in line
    assert done_message({"stages": []}, STAGE_CHAIN, len(STAGE_CHAIN)) == "done - last stage"
