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


def test_final_llm_reads_one_page_at_a_time():
    """2026-12-13 (user: Final (LLM) slow): a page join reads Final (LLM) per page (LATERAL on
    page_id), not the union of both tables for the whole database."""
    from app.services import final_source

    source = ("(SELECT l.\"page_id\" FROM imaging_final_llm l WHERE __L__ UNION ALL SELECT x.\"page_id\" "
              "FROM imaging_final x WHERE __X__ AND NOT EXISTS (SELECT 1 FROM imaging_final_llm y "
              "WHERE y.page_id = x.page_id))")
    token = final_source.use("final_llm")
    try:
        joined = final_source.sql("SELECT 1 FROM page_list p LEFT JOIN imaging_final f ON f.page_id = p.id", ready=source)
        plain = final_source.sql("SELECT 1 FROM imaging_final f", ready=source)
    finally:
        final_source.reset(token)
    assert "LEFT JOIN LATERAL (SELECT" in joined and "l.page_id = p.id" in joined and "x.page_id = p.id" in joined
    assert "__L__" not in plain and "WHERE TRUE" in plain


def test_accuracy_final_llm_is_a_second_call_over_final():
    """2026-12-13 (user: "2 calls - one for final and one with LLM"): a page with an
    imaging_final_llm row takes its Final cells from it; one without keeps Final."""
    from app.services import accuracy_cache as ac

    names = [f"c{i}" for i in range(40)]
    names[19] = "page_name"
    for i, (name, _read) in enumerate(ac._LLM_FINAL_COLUMNS[:-1]):
        names[20 + i] = name
    names[-1] = "text"
    final_row = ["chart"] + [None] * 39
    final_row[19] = "1.jpg"
    final_row[20] = "Final type"
    other = list(final_row)
    other[19] = "2.jpg"
    hit = ("LLM type",) + (None,) * (len(ac._LLM_FINAL_COLUMNS) - 2) + ("rule",) + (["x"], True, "N", None, None, "F2F", "0.9")
    llm = {("chart", "1.jpg"): hit}
    rows = ac._with_llm_final([tuple(final_row), tuple(other)], names, llm)
    assert rows[0][20] == "LLM type" and rows[0][-1] == "rule"
    assert rows[1][20] == "Final type"
    inputs = ac._inputs_with_llm_final([("chart", "1.jpg") + (None,) * 13, ("chart", "2.jpg") + (None,) * 13], llm)
    assert inputs[0][8:] == (["x"], True, "N", None, None, "F2F", "0.9") and len(inputs[0]) == 15
    assert inputs[1] == ("chart", "2.jpg") + (None,) * 13


def test_the_summary_scores_final_llm_blank_junk():
    """2026-12-13 (user: "The app still shows them as wrong in summary"): an un-junked page is scored on
    Final (LLM)'s verdict; a page Final (LLM) gives none keeps the report's."""
    from app.services import accuracy_cache as ac

    names = ["chart"] + [f"c{i}" for i in range(1, 19)] + ["page_name"] + [n for n, _r in ac._LLM_FINAL_COLUMNS[:-1]] + ["text"]
    at = names.index("blank_junk_flag")
    row = ["chart"] + [None] * (len(names) - 1)
    row[19], row[at] = "30.png", "junk"
    width = len(ac._LLM_FINAL_COLUMNS)
    unjunked = tuple("not_blank_junk" if n == "blank_junk_flag" else None for n, _r in ac._LLM_FINAL_COLUMNS)
    assert ac._with_llm_final([tuple(row)], names, {("chart", "30.png"): unjunked + (None,) * 7})[0][at] == "not_blank_junk"
    assert ac._with_llm_final([tuple(row)], names, {("chart", "30.png"): (None,) * (width + 7)})[0][at] == "junk"


def test_the_no_llm_extracted_select_names_its_columns():
    """2026-12-14: unnamed, Postgres called the No-LLM select's CASE columns "case" and the Final (LLM) overlay
    missed the Blank / Junk flag (66946036-style pages Final (LLM) Junk scored on the stage's No)."""
    from app.services import accuracy_cache as a

    head = a._SELECT_RAW.split("FROM")[0]
    for name in ("blank_junk_flag", "junk_subtype", "page_subtype", "classification_category", "extracted_name",
                 "extracted_dob", "date_of_service_from", "date_of_service_to"):
        assert f"AS {name}" in head, name


def test_the_llms_other_names_stand_once_it_answered():
    """2026-12-15 (user: "If i send 2 and it has 1 - it should do that"; was 2026-12-14: an empty list fell back to
    Extracted's): an answered member keeps the LLM's list, empty too; an unanswered one reads Final's."""
    from app.services import accuracy_cache as a

    assert "->> 'method' IN ('llm', 'not_found', 'non_codable') THEN COALESCE(" in a._LLM_FINAL
    assert "ELSE to_jsonb(m) -> 'other_names' END" in a._LLM_FINAL


def test_the_algo_sequence_survives_the_final_llm_overlay():
    """2026-12-14 (user: Page Sequencing tab): s.seq follows Final's cells and is the page's own."""
    from app.services.accuracy_cache import (_INPUT_FINAL_AT, _LLM_FINAL_COLUMNS, _LLM_INPUT_COLUMNS,
                                             _confidence_inputs, _inputs_with_llm_final)

    final_cells = [None] * len(_LLM_INPUT_COLUMNS)
    row = ("chart", "p1.png", None, None, None, None, None, None, *final_cells, 7)
    assert len(row) == _INPUT_FINAL_AT + len(_LLM_INPUT_COLUMNS) + 1
    hit = (None,) * len(_LLM_FINAL_COLUMNS) + ([], True) + (None,) * (len(_LLM_INPUT_COLUMNS) - 2)
    merged = _inputs_with_llm_final([row], {("chart", "p1.png"): hit})
    assert _confidence_inputs(merged)[("chart", "p1.png")]["actualSequence"] == 7
    assert _confidence_inputs([row])[("chart", "p1.png")]["actualSequence"] == 7
