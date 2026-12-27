"""review-ui's accuracy scoring on the backend (app/services/accuracy_scoring) gives exactly what the
frontend's accuracy.ts scoreChart gives.

tests/fixtures/accuracy_parity/cases.json.gz holds 40 synthetic placeholder charts (as the Pydantic models
dump them; half with whitespace / case noise) and the TypeScript's output for each mode, made by running
the real TypeScript through esbuild and node. No node is needed here. Plus a few readable rules.
"""
import gzip
import json
import math
from pathlib import Path

import pytest

from app.services.accuracy_scoring import MODES, score_chart

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "accuracy_parity" / "cases.json.gz"


def _load():
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as f:
        return json.load(f)


_DATA = _load()


def _diffs(expected, actual, path="", out=None):
    """Differences between two JSON values; numbers compared to 1e-9."""
    out = [] if out is None else out
    if isinstance(expected, bool) or isinstance(actual, bool):
        if expected is not actual:
            out.append((path, expected, actual))
    elif isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        if not math.isclose(expected, actual, rel_tol=0, abs_tol=1e-9):
            out.append((path, expected, actual))
    elif isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(set(expected) | set(actual)):
            if key not in expected or key not in actual:
                out.append((f"{path}.{key}", expected.get(key, "<missing>"), actual.get(key, "<missing>")))
            else:
                _diffs(expected[key], actual[key], f"{path}.{key}", out)
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            out.append((f"{path}.length", len(expected), len(actual)))
        else:
            for i, (e, a) in enumerate(zip(expected, actual)):
                _diffs(e, a, f"{path}[{i}]", out)
    elif expected != actual:
        out.append((path, expected, actual))
    return out


@pytest.mark.parametrize("mode", MODES)
def test_the_port_reproduces_the_typescript(mode):
    assert len(_DATA["cases"]) == 40
    for i, case in enumerate(_DATA["cases"]):
        result = score_chart(case["doc"], chart_id=case["chartId"], chart_name=case["chartName"],
                             confidence_pages=case["confidencePages"], mode=mode)
        found = _diffs(_DATA["expected"][mode][i], json.loads(json.dumps(result)))
        assert not found, f"case {i} ({mode}): {found[:5]}"


def test_the_data_files_are_the_frontends():
    root = Path(__file__).resolve().parents[1] / "review-ui"
    for name in ("gtPageTypeCanon.json", "pageTaxonomy.json", "pageTypeAccept.json", "confidenceScores.json"):
        front = (root / "frontend" / "src" / name).read_bytes()
        back = (root / "backend" / "app" / "data" / name).read_bytes()
        assert front == back, f"copy review-ui/frontend/src/{name} to review-ui/backend/app/data/"


def test_the_fixture_scores_something_in_every_metric():
    totals = {}
    for chart in _DATA["expected"]["final"]:
        for metric, tally in chart["metrics"].items():
            totals[metric] = totals.get(metric, 0) + tally["scored"]
    assert all(n > 0 for n in totals.values()), totals


# --- readable rules ------------------------------------------------------------------------------

ALL_SECTIONS = {k: True for k in ("member", "dos", "hw", "quality", "rotation", "junk", "codeable", "encounter",
                                  "sequencing", "verification")}


def _page(n, gt, **values):
    page = {"pageNumber": n, "fileName": f"{n}.png", "blankOrJunk": "No", "isDuplicate": False,
            "orientationAngle": 0, "groundTruth": {"pageNumber": n, **gt}}
    page.update(values)
    return page


def _score(*pages, manifest=None, mode="final"):
    doc = {"folder_id": "chart-x", "manifest": manifest or {"member": "Jane Placeholder", "dob": "1950-01-02"},
           "pages": list(pages), "sectionsProcessed": ALL_SECTIONS}
    return score_chart(doc, mode=mode)


def test_page_type_partial_same_l1():
    # Radiology Report is Lab Report > Radiology Report; Lab Report > Lab Result shares the L1: Partial.
    result = _score(_page(1, {"encounterType": "Radiology Report"},
                          pageType="Lab Report (Lab Result)", finalPageType="Lab Report (Lab Result)"))
    assert result["pages"][0]["scores"]["pageType"] == "maybe"
    assert result["metrics"]["pageType"]["maybe"] == 1
    exact = _score(_page(1, {"encounterType": "Radiology Report"}, finalPageType="Lab Report (Radiology Report)"))
    assert exact["pages"][0]["scores"]["pageType"] == "yes"


def test_dos_not_scored_when_either_side_calls_the_page_blank_or_junk():
    gt = {"dosFrom": "2024-03-15", "dosTo": "2024-03-15", "blankPage": "Yes"}
    result = _score(_page(1, gt, finalDosFrom="2024-03-15", dosFrom="2024-03-15"))
    assert result["pages"][0]["scores"]["dos"] is None
    pipeline_side = _score(_page(1, {"dosFrom": "2024-03-15", "blankPage": "No"}, blankOrJunk="Yes (Junk)",
                                 finalDosFrom="2024-03-15"))
    assert pipeline_side["pages"][0]["scores"]["dos"] is None
    scored = _score(_page(1, {"dosFrom": "2024-03-15", "dosTo": "2024-03-15"}, finalDosFrom="2024-03-15"))
    assert scored["pages"][0]["scores"]["dos"] == "yes"


def test_member_yes_when_the_manifest_member_is_found_and_no_when_another_person_is():
    member = _score(_page(1, {"memberName": "Yes"}, memberName="Jane Placeholder"))
    assert member["pages"][0]["scores"]["member"] == "yes"
    other = _score(_page(1, {"memberName": "Yes"}, memberName="John Sample"))
    assert other["pages"][0]["scores"]["member"] == "no"
    assert other["memberMatrix"]["cells"] == {"name|yes|no": 1}
    unlabelled = _score(_page(1, {"memberName": "", "rotation": "0"}, memberName="Jane Placeholder"))
    assert unlabelled["pages"][0]["scores"]["member"] is None


def test_overall_counts_the_streams_matched_out_of_seven():
    gt = {"memberName": "Yes", "memberDob": "Yes", "dosFrom": "2024-03-15", "dosTo": "2024-03-15", "blankPage": "No",
          "encounterType": "Progress Note", "codeable": "Codable", "providerSignature": "Yes", "rotation": "90"}
    values = {"memberName": "Jane Placeholder", "memberDob": "1950-01-02", "finalDosFrom": "2024-03-15",
              "finalPageType": "Progress Note (Assessment and Plan)", "finalCodeable": "Codable",
              "providerSignature": "Yes"}
    one_miss = _score(_page(1, gt, **values))  # upright, the ground truth says 90°
    page = one_miss["pages"][0]
    assert page["scores"]["orientation"] == "no"
    assert page["matches"] == 6 and page["overall"] == "no"
    assert one_miss["overall"]["maybe"] == 1 and one_miss["overall"]["matched"][6] == 1
    all_seven = _score(_page(1, gt, **values, orientationAngle=270))  # 90 and 270 count as one (2026-12-23)
    assert all_seven["pages"][0]["matches"] == 7 and all_seven["pages"][0]["overall"] == "yes"
    assert all_seven["overall"]["matched"] == [None] * 7 + [1]


def test_whitespace_reads_as_javascript_reads_it():
    # A byte-order mark is whitespace to JS \s: the Final type equals the Extracted one, so its confidence
    # is not capped at 90% (2026-12-03 rule) in the Final-or-Extracted modes.
    page = _page(1, {"encounterType": "Referral"}, hasFinal=True, finalConfidences={"page_type": 0.99},
                 pageType="Provider\ufeffLetter\ufeff(Referral)", finalPageType="Provider Letter (Referral)")
    for mode in ("extracted", "both"):
        assert _score(page, mode=mode)["pages"][0]["features"]["page_type"] == 0.99


def test_a_page_without_ground_truth_is_not_scored():
    result = _score({"pageNumber": 1, "fileName": "1.png", "groundTruth": None})
    assert result["pages"] == [] and result["overall"]["scored"] == 0


def test_unknown_mode_is_refused():
    with pytest.raises(ValueError):
        score_chart({"pages": []}, mode="final_llm")


def test_the_report_input_marks_no_ink_pages_blank_as_the_browser_does():
    """frontend api.ts withDuplicateValues: no blank / junk verdict + an image stage "blank" = "Yes (Blank)"."""
    from app.services.accuracy_scoring import report_input

    doc = {"folder_id": "C", "pages": [
        {"pageNumber": 1, "blankOrJunk": "", "documentType": " Blank "},
        {"pageNumber": 2, "blankOrJunk": None, "documentType": "", "handwrittenOrPrinted": "blank"},
        {"pageNumber": 3, "blankOrJunk": "No", "documentType": "blank"},
        {"pageNumber": 4, "blankOrJunk": "", "documentType": "printed"}]}
    assert [p["blankOrJunk"] for p in report_input(doc)["pages"]] == ["Yes (Blank)", "Yes (Blank)", "No", ""]


def test_the_postgres_report_carries_the_backend_scores():
    from app.core.schemas import AccuracyChartPayload, AccuracyReportResponse, ImagingDocumentResponse
    from app.services import accuracy_cache

    doc = ImagingDocumentResponse(folder_id="C1", pages=[])
    report = AccuracyReportResponse(charts=[AccuracyChartPayload(chartId="C1", chartName="C1", document=doc)])
    scored = accuracy_cache._scored_postgres(report, "final")
    assert scored.charts[0].scored["chartId"] == "C1" and "metrics" in scored.charts[0].scored
    slim = accuracy_cache._slim(scored, with_document=False)
    assert slim.charts[0].document is None and slim.charts[0].scored is not None
