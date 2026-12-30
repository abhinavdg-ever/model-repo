"""2026-11-07 (user): monitoring: time, Doc Intel cost and LLM tokens per run (run_usage);
2026-12-06 (user): cost per page (page_usage), prices from resources/canon/price_canon.json,
Doc Intel at the client's $0.60 per 1,000 pages."""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from apps.worker import usage  # noqa: E402

RUN = {"chart_id": 7, "chart_name": "c7", "trigger_id": "T1", "trigger": "batch-run", "status": "completed",
       "started": "2026-11-07T10:00:00+05:30", "ended": "2026-11-07T10:05:00+05:30", "seconds": 300.0,
       "pages": 120, "ocr": True, "docintel_pages": 80, "partial": ""}
FINAL2 = {"stages": {"ocr_final2:1": {"used_azure": True, "azure_pages": 3, "azure_page_ids": [11, 12, 13],
                                      "skipped": 0}}}
TOKENS = {"in": 4000, "cached_in": 1000, "out": 500, "reasoning": 200}


def test_doc_intel_is_priced_from_the_canon_at_the_client_price():
    assert usage.docintel_price_per_1000() == Decimal("0.6")
    row = usage.build(RUN, {"stage_seconds": {"ocr_final2:1": 61.04}}, [])
    assert row["docintel_cost"] == Decimal("0.0480")  # 80 pages from the older count
    assert row["stage_seconds"] == {"ocr_final2:1": 61.0} and row["llm_cost"] == 0 and row["currency"] == "USD"


def test_each_page_azure_read_gets_a_page_row_and_the_run_is_their_sum():
    row = usage.build(RUN, FINAL2, [])
    pages = row["page_usage"]
    assert [p["page_id"] for p in pages] == [11, 12, 13]
    assert all(p["docintel_used"] and p["docintel_cost"] == Decimal("0.000600") for p in pages)
    assert row["docintel_pages"] == 3 and row["docintel_cost"] == Decimal("0.0018")
    skipped = {"stages": {"ocr_final2:1": {"skipped": True, "used_azure": True, "azure_page_ids": [11]}}}
    assert usage.build({**RUN, "docintel_pages": 0}, skipped, [])["page_usage"] == []  # skip_ocr: not billed


def test_llm_calls_go_on_their_page_with_modules_cases_and_cached_price():
    usage.add_llm_call(7, "gpt-5-mini", TOKENS, page_id=12, modules=("dos", "member"), cases=("D1 low_confidence", "M2"))
    usage.add_llm_call(7, "gpt-5-mini", TOKENS, page_id=12, modules=("blank_junk",))
    usage.add_llm_call(7, "gpt-5-mini", TOKENS)  # no page: the run only
    usage.add_llm_call(8, "gpt-5-mini", TOKENS, page_id=1)  # another chart: not this run's
    row = usage.build(RUN, FINAL2, usage.take_llm(7))
    page = next(p for p in row["page_usage"] if p["page_id"] == 12)
    assert page["llm_used"] and page["llm_dos_used"] and page["llm_member_used"] and page["llm_blank_junk_used"]
    assert not page["llm_provider_used"] and page["llm_cases"] == ["D1", "M2"] and page["llm_calls"] == 2
    assert (page["llm_input_tokens"], page["llm_cached_input_tokens"], page["llm_output_tokens"],
            page["llm_reasoning_tokens"]) == (8000, 2000, 1000, 400)
    one = (3000 * Decimal("0.00025") + 1000 * Decimal("0.000025") + 500 * Decimal("0.002")) / 1000
    assert page["llm_cost"] == (2 * one).quantize(Decimal("0.000001"))
    assert page["total_cost"] == page["llm_cost"] + page["docintel_cost"]
    assert row["llm_usage"]["gpt-5-mini"]["calls"] == 3 and row["llm_prompt_tokens"] == 12000
    assert row["llm_cost"] == (3 * one).quantize(Decimal("0.0001"))
    assert usage.take_llm(7) == []
    usage.take_llm(8)


def test_a_deployment_without_a_price_records_tokens_at_cost_zero():
    usage.add_llm_call(9, "unknown-model", {"in": 10, "out": 5}, page_id=3)
    row = usage.build({**RUN, "chart_id": 9}, {}, usage.take_llm(9))
    assert row["llm_prompt_tokens"] == 10 and row["llm_cost"] == 0 and row["page_usage"][0]["llm_cost"] == 0


def _table(name: str) -> str:
    schema = (Path(__file__).resolve().parents[1] / "schema" / "schema.sql").read_text(encoding="utf-8")
    table = schema[schema.index(f"CREATE TABLE {name} ("):]
    return table[: table.index(");")]


def test_the_rows_match_the_tables():
    for column in usage.COLUMNS:
        assert f"\n    {column} " in _table("run_usage"), column
    # The page rows are kept by the memory / Cosmos stores only: Postgres page_usage was dropped (2026-12-27).
    assert "CREATE TABLE page_usage (" not in (Path(__file__).resolve().parents[1] / "schema" / "schema.sql").read_text(encoding="utf-8")


def test_the_memory_store_keeps_the_page_rows():
    from common.db import insert_run_usage
    from common.db.memory_store import MemoryStore

    store = MemoryStore()
    row = usage.build(RUN, FINAL2, [])
    insert_run_usage(store, row, usage.COLUMNS, page_columns=usage.PAGE_COLUMNS)
    assert [p["page_id"] for p in store.run_usage[-1]["page_usage"]] == [11, 12, 13]
