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
