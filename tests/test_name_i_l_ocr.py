"""2026-12-29 (user: the algorithm read "AI Jones" where the ground truth / manifest has "Al Jones" and the
page came out No): a capital I and a small l look alike on a scan, so name matching treats them as one letter.
Placeholder names only."""
from app.services.accuracy_scoring.member_match import name_matches_manifest
from app.services.excel_compare.normalizer import names_match
from modules.member.engine import names_conflict
from modules.member.extractors.rule_based.name_common import name_matches


def test_accuracy_view_matches_ai_to_al():
    assert name_matches_manifest("AI Jones", "Al Jones")
    assert name_matches_manifest("Jones, Al", "AI JONES")
    assert not name_matches_manifest("Ed Jones", "Al Jones")


def test_manual_review_matches_ai_to_al():
    assert names_match("Al Jones", "AI Jones")
    assert not names_match("Al Jones", "Ed Jones")


def test_pipeline_member_rules_match_ai_to_al():
    assert name_matches("AI Jones", "Al", "Jones", "", "2")
    assert not name_matches("Ed Jones", "Al", "Jones", "", "2")


def test_ai_and_al_are_one_person_not_two():
    assert not names_conflict("AI Jones", "Al Jones")
    assert names_conflict("Ed Brown", "Al Jones")
