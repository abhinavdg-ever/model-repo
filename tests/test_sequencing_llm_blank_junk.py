"""2026-12-22 (user: "if LLM makes junk into non junk -> page sequencing doesn't pick it")."""
from unittest import mock

from modules.sequencing import stage


def test_the_blank_junk_llm_answer_is_used_by_sequencing():
    flags = {1: "junk", 2: "not_blank_junk", 3: "not_blank_junk", 4: "duplicate"}
    answers = {1: {"flag": "not_blank_junk", "task": "bj_low_confidence"},
               2: {"flag": "junk", "task": "bj_low_confidence"},
               3: {"flag": "junk", "task": "bj_placeholder"},
               4: {"flag": "not_blank_junk"}}
    with mock.patch("common.llm_answers.read", return_value=answers):
        out = stage.llm_blank_junk("chart", flags)
    assert out == {1: "not_blank_junk", 2: "not_blank_junk", 3: "junk", 4: "duplicate"}
