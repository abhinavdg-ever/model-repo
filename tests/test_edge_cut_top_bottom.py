"""2026-12-30 (user: "Side cuts should be non readable.. up down not"; "for this force member LLM"): a line cut by
the top or bottom edge sends the page to the member LLM (mem.edge_cut) and never changes readability. Made-up text."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.ocr.edge_cut import line_cut_top_bottom  # noqa: E402

W, H = 1000.0, 1600.0
BODY = [("Patient was seen today for follow up of chronic conditions", 60, 200, 900, 220),
        ("Plan reviewed with the patient and family members present", 60, 240, 900, 260)]
GARBLED = "Mnqzrt Vlakpo (MPN 99999) Drintad hu Qzwerty Plokjh [QZXW9999 at 2/12/25 0:04 AM"


def _layout(*extra):
    return {"width": W, "height": H, "lines": BODY + list(extra), "source": "test"}


def _image(tmp_path, cut_at=None):
    from PIL import Image, ImageDraw

    img = Image.new("L", (int(W), int(H)), 255)
    draw = ImageDraw.Draw(img)
    if cut_at == "bottom":
        for x in range(60, 700, 9):  # the tops of letters cut by the bottom edge
            draw.rectangle([x, H - 12, x + 4, H - 1], fill=0)
    path = tmp_path / "page.png"
    img.save(path)
    return path


def test_a_misread_line_cut_by_the_bottom_edge_is_found(tmp_path):
    got = line_cut_top_bottom(_layout((GARBLED, 60, 1585, 700, 1600)), _image(tmp_path, "bottom"))
    assert got["cut"] and got["edge"] == "bottom" and got["image_confirmed"] is True
    assert "Drintad" not in got["reason"]  # numbers only, no page text


def test_no_ink_at_the_edge_is_no_cut(tmp_path):
    assert not line_cut_top_bottom(_layout((GARBLED, 60, 1585, 700, 1600)), _image(tmp_path))["cut"]


def test_a_footer_above_the_margin_or_in_real_words_is_no_cut(tmp_path):
    image = _image(tmp_path, "bottom")
    assert not line_cut_top_bottom(_layout((GARBLED, 60, 1500, 700, 1520)), image)["cut"]
    real = ("Page 3 of 4 printed by the clinic office at the main street", 60, 1585, 700, 1600)
    assert not line_cut_top_bottom(_layout(real), image)["cut"]


def test_without_the_image_a_mostly_misread_edge_line_counts():
    assert line_cut_top_bottom(_layout((GARBLED, 60, 1585, 700, 1600)))["cut"]


def test_the_member_llm_is_forced_and_readability_untouched():
    from modules.llm_assist import final_stage

    row = {"page_type": "Progress Note", "page_subtype": "Others", "member_name": "Jane Doe", "member_dob": "1950-01-02"}
    got = final_stage.scenario_reasons(1, row, {}, encounter_first=False, closes_document=False,
                                       edge_line_cut={"cut": True, "edge": "bottom"})
    assert got.get("member") == ["mem.edge_cut"]
    assert "mem.edge_cut" not in str(final_stage.scenario_reasons(1, row, {}, encounter_first=False,
                                                                  closes_document=False))
