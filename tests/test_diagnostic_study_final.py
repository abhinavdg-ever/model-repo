"""2026-12-14 (user): a short Electrocardiogram / Holter page is Non-Codable; a Diagnostic Study page with no
DOS carries the study's date before it."""
from modules.imaging_final import chart_codability
from modules.imaging_final.final_dos import carry_diagnostic_study

EKG = {"page_type": "Lab Report (Diagnostic Study)", "page_subtype": "Electrocardiogram (EKG/ECG) Report",
       "codability": "Codable"}
HOLTER = {"page_type": "Lab Report (Diagnostic Study)", "page_subtype": "Holter Monitor Report", "codability": "Codable"}


def test_short_ekg_and_holter_pages_are_non_codable():
    rows = {1: dict(EKG), 2: dict(EKG), 3: dict(HOLTER)}
    texts = {1: "ECG 12 lead\nRate 72 PR 160", 2: "Interpretation " + "sinus rhythm normal axis " * 40, 3: "Holter"}
    chart_codability.apply(rows, [1, 2, 3], {}, texts)
    assert rows[1]["codability"] == "Non-Codable" and rows[3]["codability"] == "Non-Codable"
    assert rows[2]["codability"] == "Codable"
    assert rows[1]["is_readable"] is True and rows[1]["readability_rule"] == "EKG" and "is_readable" not in rows[2]


def test_a_diagnostic_study_page_carries_the_study_date():
    page = lambda dos=None, pt=EKG: {**pt, "dos_from": dos, "dos_to": dos, "confidences": {"dos": 0.9}}
    rows = {1: page("2024-04-09"), 2: page(), 3: {**page(), "blank_junk_flag": "junk"}, 4: page(),
            5: page(pt={"page_type": "Progress Note", "page_subtype": "Assessment and Plan"}), 6: page()}
    assert carry_diagnostic_study(rows, [1, 2, 3, 4, 5, 6]) == 2
    assert rows[2]["dos_from"] == rows[4]["dos_from"] == "2024-04-09" and rows[2]["confidences"]["dos"] == 0.81
    assert rows[3]["dos_from"] is None and rows[6]["dos_from"] is None
    # 2026-12-21: dos_source is VARCHAR(10), CHECK page / document / duplicate -- anything else failed the whole
    # chart's imaging_final write.
    assert rows[2]["dos_source"] == rows[4]["dos_source"] == "page"
