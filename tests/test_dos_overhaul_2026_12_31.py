"""DOS overhaul (2026-12-31, user): page groups, body keyless dates, the encounter rule E1-E8, the two LLM questions."""
from modules.dos.dos_logic import body_keyless_dates, detect_dos_per_page, page_kind, profile
from modules.imaging_final.final_dos import encounter_rules, stay_key_rule
from modules.llm_assist.final_stage import scenario_reasons

FILL = "Patient seen in clinic today\nHistory reviewed\nNo acute distress"


def _pages(*bodies, **kwargs):
    text = "".join(f"===== {i}.jpg =====\n{body}\n" for i, body in enumerate(bodies, 1))
    return detect_dos_per_page(text, **kwargs)


def _kv(key, tier, iso, sentence, score):
    return {"iso": iso, "iso_to": "", "raw": iso, "sentence": sentence, "tier": tier, "keyword": key,
            "confidence": score, "model_scored": True, "rule_score": 0.8}


class TestPageGroups:
    def test_l2_paths_pick_the_group(self):
        prof = profile()
        assert page_kind("Lab Report > Radiology Report", prof) == "diagnostic"
        assert page_kind("Lab Report > Pathology Report", prof) == "pathology"
        assert page_kind("Lab Report", prof) == "lab"
        assert page_kind("Progress Note > Office Visit", prof) == "note"
        assert page_kind("Demographics", prof) == "list"

    def test_a_performed_key_is_no_candidate_on_a_notes_page(self):
        rows = [_kv("Exam Date", "service", "2024-08-05", "EXAM DATE: 8/5/2024", 0.9)]
        note = _pages("x", kv_dates={"1.jpg": rows}, page_families={"1.jpg": "Progress Note"})[0]
        assert note["dos_from_iso"] == ""
        lab = _pages("x", kv_dates={"1.jpg": rows}, page_paths={"1.jpg": "Lab Report > Radiology Report"})[0]
        assert lab["dos_from_iso"] == "2024-08-05"

    def test_collected_comes_before_service_on_a_lab_page(self):
        rows = [_kv("Date of Service", "service", "2024-03-02", "Date of Service: 03/02/2024", 0.9),
                _kv("Collected", "service", "2024-03-01", "Collected: 03/01/2024", 0.7)]
        hit = _pages("x", kv_dates={"1.jpg": rows}, page_families={"1.jpg": "Lab Report"})[0]
        assert hit["dos_from_iso"] == "2024-03-01"


class TestBodyKeylessDates:
    def test_a_lone_body_date_is_read_and_edges_are_not(self):
        text = f"03/01/2024 header\n{FILL}\n04/15/2024\nPlan discussed\nMore notes\nfooter 05/01/2024"
        assert [c["iso"] for c in body_keyless_dates(text)] == ["2024-04-15"]

    def test_birth_and_stamp_lines_are_skipped(self):
        text = f"top\n{FILL}\nDOB: 04/15/1960\nPrinted 04/16/2024\nnext appointment 05/01/2024\nend\nx\ny"
        assert body_keyless_dates(text) == []

    def test_a_notes_page_takes_a_keyless_date_capped_and_a_list_page_does_not(self):
        body = f"top\n{FILL}\n04/15/2024\nPlan discussed\nend\nlast"
        note = _pages(body, page_families={"1.jpg": "Progress Note"})[0]
        assert note["dos_from_iso"] == "2024-04-15" and note["confidence"] <= 0.6
        listed = _pages(body, page_families={"1.jpg": "Demographics"})[0]
        assert listed["dos_from_iso"] == ""


def _row(page_type, dos=None, encounter="Outpatient", subtype=None):
    return {"page_type": page_type, "page_subtype": subtype, "dos_from": dos, "dos_to": dos,
            "encounter_type": encounter, "confidences": {"dos": 0.8}}


def _dos_row(iso, key, sticky=False):
    return {"dates": [{"date_of_service_from": iso, "source_keyword": key, "sticky": sticky}], "match_type": "kv"}


def _staged(key, iso, score, region="body"):
    return [{"accepted": True, "key": key, "dos_from": iso, "model_score": score, "region": region,
             "sentence": f"{key}: {iso}"}]


class TestEncounterRule:
    def test_e1_e3_later_pages_lose_their_dates(self):
        rows = {1: _row("Progress Note", "2024-03-01"), 2: _row("Progress Note", "2024-03-05")}
        out = encounter_rules(rows, [[1, 2]], {}, {1: "2024-03-01", 2: "2024-03-05"}, {}, exempt=set())
        assert rows[1]["dos_from"] == "2024-03-01" and rows[2]["dos_from"] is None
        assert rows[2]["confidences"]["dos"] == 0.9 and out["E3"] == 1

    def test_e2_the_first_page_takes_a_service_date_from_page_two(self):
        rows = {1: _row("Progress Note"), 2: _row("Progress Note")}
        out = encounter_rules(rows, [[1, 2]], {}, {}, {2: _staged("Date of Service", "2024-03-01", 0.8)}, exempt=set())
        assert rows[1]["dos_from"] == "2024-03-01" and rows[1]["confidences"]["dos"] == 0.72 and out["E2"] == 1

    def test_e2_with_nothing_found_flags_missed_first(self):
        rows = {1: _row("Progress Note"), 2: _row("Progress Note")}
        assert encounter_rules(rows, [[1, 2]], {}, {}, {}, exempt=set())["missed_first"] == [1]

    def test_e5_a_strong_later_date_is_flagged(self):
        rows = {1: _row("Progress Note", "2024-03-01"), 2: _row("Progress Note")}
        out = encounter_rules(rows, [[1, 2]], {}, {1: "2024-03-01"}, {2: _staged("Date of Service", "2024-04-01", 0.9)},
                              exempt=set())
        assert out["later_strong"][2]["iso"] == "2024-04-01"
        header = encounter_rules(rows, [[1, 2]], {}, {1: "2024-03-01"},
                                 {2: _staged("Date of Service", "2024-04-01", 0.9, region="header")}, exempt=set())
        assert header["later_strong"] == {}

    def test_e7_inpatient_daily_note_keeps_its_service_date(self):
        rows = {1: _row("Discharge Summary", "2024-03-01", "Inpatient"), 2: _row("Progress Note", "2024-03-03", "Inpatient")}
        encounter_rules(rows, [[1, 2]], {2: _dos_row("2024-03-03", "Date of Service")}, {1: "2024-03-01", 2: "2024-03-03"},
                        {}, exempt=set())
        assert rows[2]["dos_from"] == "2024-03-03"

    def test_e8_a_lab_page_keeps_its_collected_date(self):
        rows = {1: _row("Progress Note", "2024-03-01"), 2: _row("Lab Report", "2024-02-27")}
        encounter_rules(rows, [[1, 2]], {2: _dos_row("2024-02-27", "Collected")}, {1: "2024-03-01", 2: "2024-02-27"},
                        {}, exempt=set())
        assert rows[2]["dos_from"] == "2024-02-27"

    def test_exempt_pages_and_lab_encounters_are_left_alone(self):
        rows = {1: _row("Progress Note", "2024-03-01"), 2: _row("Progress Note", "2024-03-09")}
        encounter_rules(rows, [[1, 2]], {}, {1: "2024-03-01", 2: "2024-03-09"}, {}, exempt={2})
        assert rows[2]["dos_from"] == "2024-03-09"
        labs = {1: _row("Lab Report", "2024-03-01"), 2: _row("Lab Report", "2024-03-02")}
        encounter_rules(labs, [[1, 2]], {}, {1: "2024-03-01", 2: "2024-03-02"}, {}, exempt=set())
        assert labs[2]["dos_from"] == "2024-03-02"

    def test_a_print_date_on_two_encounters_is_dropped_from_the_first_page(self):
        rows = {1: _row("Progress Note", "2024-06-30"), 2: _row("Progress Note", "2024-06-30")}
        dos = {1: _dos_row("2024-06-30", "Date", sticky=True), 2: _dos_row("2024-06-30", "Date", sticky=True)}
        out = encounter_rules(rows, [[1], [2]], dos, {1: "2024-06-30", 2: "2024-06-30"}, {}, exempt=set())
        assert rows[1]["dos_from"] is None and out["print_date"] == 2 and out["missed_first"] == [1, 2]

    def test_e6_admit_date_outside_inpatient_is_not_found(self):
        rows = {1: _row("Progress Note", "2024-03-01")}
        dos = {1: {"dates": [{"date_of_service_from": "2024-03-01", "source_keyword": "Admission Date"}], "match_type": "kv"}}
        assert stay_key_rule(rows, dos, {1: "2024-03-01"}) == 1 and rows[1]["dos_from"] is None


class TestLlmQuestions:
    def _reasons(self, flag, blocks=None):
        row = {"page_type": "Progress Note", "dos_from": None, "member_name": "x", "member_dob": "2000-01-01",
               "confidences": {}}
        return scenario_reasons(1, row, blocks or {"dos": ["low confidence"]}, encounter_first=False,
                                closes_document=False, dos_encounter=flag).get("dos") or []

    def test_a_later_page_is_asked_only_later_strong(self):
        assert self._reasons("later_strong") == ["dos.later_strong"]
        assert self._reasons("later") == []

    def test_a_first_page_with_no_date_asks_missed_first(self):
        assert "dos.missed_first" in self._reasons("missed_first")


def test_a_lab_or_radiology_page_with_no_date_always_asks_the_llm():
    """2027-01-01 (user: "Lab Report/Radiology Report -> No Date found - Send to LLM")."""
    from modules.llm_assist import final_stage as fs

    def reasons(row):
        return fs.scenario_reasons(1, row, {}, encounter_first=False, closes_document=False).get("dos") or []

    assert "dos.report_no_date" in reasons({"page_type": "Lab Report", "page_subtype": "Radiology Report"})
    assert "dos.report_no_date" in reasons({"page_type": "Lab Report", "page_subtype": "Lab Result"})
    assert "dos.report_no_date" not in reasons({"page_type": "Lab Report", "page_subtype": "Lab Result",
                                                "dos_from": "2024-03-01"})
    assert "dos.report_no_date" not in reasons({"page_type": "Progress Note", "page_subtype": "Others"})
