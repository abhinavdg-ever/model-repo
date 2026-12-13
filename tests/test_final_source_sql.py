"""Final (LLM) accuracy (2026-12-13, user: 502): the inlined v_accuracy_page body keeps its LIKE
patterns as %% so a statement run with parameters is valid for psycopg."""
import re


def test_inlined_view_escapes_percent_signs():
    from app.services import accuracy_cache, final_source

    token = final_source.use("final_llm")
    try:
        sql = final_source.sql(accuracy_cache._SELECT_RAW, ready=True, view=accuracy_cache._VIEW)
    finally:
        final_source.reset(token)
    assert "imaging_final_llm" in sql and "FROM v_accuracy_page" not in sql
    # Every % is a %s placeholder or an escaped %%.
    assert not re.search(r"(?<!%)%(?![s%])", sql.replace("%%", ""))


def test_final_mode_leaves_the_statement_alone():
    from app.services import accuracy_cache, final_source

    token = final_source.use("final")
    try:
        assert final_source.sql(accuracy_cache._SELECT_RAW, ready=True, view=accuracy_cache._VIEW) == accuracy_cache._SELECT_RAW
    finally:
        final_source.reset(token)


def test_accuracy_reads_columns_not_whole_rows():
    """2026-12-13 (user): the report read every row through to_jsonb; columns are resolved from the
    catalog instead (a missing one is a typed NULL)."""
    from app.services import accuracy_cache as ac

    cols = {"m": {"llm_method", "llm_name"}, "f": {"signers"}, "v_accuracy_page": {"raw_page_subtype"}}
    got = ac.resolve_reads("to_jsonb(m) ->> 'llm_name', to_jsonb(m) ->> 'llm_dob', to_jsonb(f) -> 'signers', "
                           "to_jsonb(f) -> 'confidences', to_jsonb(v_accuracy_page) ? 'raw_page_subtype', "
                           "to_jsonb(v_accuracy_page) ? 'raw_junk_subtype'", cols)
    assert got == ("(m.llm_name)::text, NULL::text, to_jsonb(f.signers), NULL::jsonb, TRUE, FALSE")
    view = ac.resolve_reads(ac._VIEW, {a: {"llm_method"} for a in ac._TABLE_OF})
    assert "to_jsonb(m)" not in view and "to_jsonb(pc)" not in view and "to_jsonb(f)" not in view
