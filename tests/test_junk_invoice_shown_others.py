"""2026-12-21 (user): a junk page with the old junk sub-type Invoice shows Others."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.store.rows import _blank_junk_ui  # noqa: E402


def test_junk_invoice_reads_others():
    assert _blank_junk_ui("junk", "Invoice") == ("Yes (Junk)", False, "Others")
    assert _blank_junk_ui("junk", "Cover Page") == ("Yes (Junk)", False, "Cover Page")
