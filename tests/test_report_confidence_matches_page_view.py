"""2026-12-10 (user): the page confidence shown on top (the page view's data) and the Confidence
Analysis (the accuracy report's data) must match: the report reads each input as the page view does."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "review-ui" / "backend"))


def _flat(sql: str) -> str:
    return re.sub(r"\s+", " ", sql)


def test_page_type_and_dos_confidence_are_the_llms_where_it_answered():
    from app.services import accuracy_cache

    sql = _flat(accuracy_cache._PAGE_CONFIDENCE_INPUTS)
    view = _flat((ROOT / "review-ui/backend/app/store/postgres/repository.py").read_text(encoding="utf-8"))
    page_type = ("(CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm' "
                 "THEN (to_jsonb(pc) ->> 'llm_confidence')::numeric ELSE pc.confidence END)")
    dos = ("(CASE WHEN /*LLM*/TRUE AND to_jsonb(d) ->> 'llm_method' IN ('llm', 'not_found', 'rejected') "
           "THEN (to_jsonb(d) ->> 'llm_confidence')::numeric ELSE d.confidence END)")
    for expr in (page_type, dos):
        assert expr in sql and expr in view


def test_a_blank_or_junk_page_has_no_codability_of_its_own():
    source = (ROOT / "review-ui/backend/app/services/accuracy_cache.py").read_text(encoding="utf-8")
    assert 'in ("blank", "junk"):' in source and "is_codeable = None" in source
