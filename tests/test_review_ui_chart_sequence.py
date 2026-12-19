"""2026-12-19 (user: "Chart level sequencing ... show in frontend"): chart_sequencing_results reaches the imaging panel."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))


def test_chart_sequence_details():
    from app.store.rows import chart_sequence_details

    got = chart_sequence_details({"sequence_method": "v9", "confidence": "0.7123", "min_confidence": 0.5,
                                  "p_out_of_order": None, "pages_moved": "3", "main_pages": 40})
    assert got.method == "v9" and got.confidence == 0.7123 and got.pagesMoved == 3 and got.pOutOfOrder is None
    assert got.mainPages == 40
    assert chart_sequence_details(None) is None and chart_sequence_details({"sequence_method": None}) is None
