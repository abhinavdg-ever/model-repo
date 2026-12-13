"""2026-12-13 (user; 52759284_47616517 page 7): "7003 Pearl Rd" (the office address) was read as the provider
"7003 Pearl, RD" -- a non-codable credential that made the encounter Non-Codable and dropped its signature."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.extraction.provider_name import extract as pe  # noqa: E402


def test_a_name_with_a_number_is_not_a_person():
    assert pe.accept_name("Heights 7003 Pearl") == ""
    assert pe.person_core_from_provider_value("7003 Pearl, RD") == ""
    assert pe.accept_name("Laszlo Tamas") == "Laszlo Tamas"


def test_a_road_is_not_the_rd_credential():
    assert pe.with_suffixes("Pearl Rd", "Pearl", (0, 5)) == ""
    assert pe.with_suffixes("Jane Smith RD", "Jane Smith", (0, 10)) == "Jane Smith, RD"
    assert pe.with_suffixes("Jane Smith, MD", "Jane Smith", (0, 10)) == "Jane Smith, MD"
