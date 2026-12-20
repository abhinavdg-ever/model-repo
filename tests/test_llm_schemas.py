"""2026-12-15 (user): every LLM answer has a Pydantic model, sent as the strict response schema and validated."""
import json
from pathlib import Path

from modules.llm_assist import schemas

PROMPTS = Path(__file__).resolve().parents[1] / "core-pipeline" / "resources" / "canon" / "llm_prompts.json"


def _objects(node):
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            yield node
        for value in node.values():
            yield from _objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from _objects(value)


def test_only_page_type_is_still_asked_the_old_way():
    """2026-12-20 (user: "Please clean the llm_assist")."""
    assert set(json.loads(PROMPTS.read_text(encoding="utf-8"))["tasks"]) == {"page_type"} == set(schemas.TASKS)


def test_every_schema_is_strict():
    for name in schemas.TASKS:
        fmt = schemas.response_format(schemas.model_for([name]))
        assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
        for obj in _objects(fmt["json_schema"]["schema"]):
            assert obj["additionalProperties"] is False
            assert set(obj["required"]) == set(obj["properties"])


def test_a_task_without_a_model_asks_for_plain_json():
    assert schemas.model_for(["no_such_task"]) is None


def test_the_call_validates_the_reply():
    from modules.llm_assist.stage import _answer

    good = {"leaf": "A", "encounter_type": None, "encounter_confidence": None, "confidence": 0.9, "reason": "r"}
    reply = {"choices": [{"message": {"content": json.dumps(good)}}]}
    out = _answer(reply, "gpt", schemas.TASKS["page_type"])
    assert out["json"]["leaf"] == "A" and out.get("validated") and "error" not in out
    bad = {"choices": [{"message": {"content": json.dumps({**good, "confidence": "high"})}}]}
    out = _answer(bad, "gpt", schemas.TASKS["page_type"])
    assert out["json"] is None and "schema" in out["error"]


def test_member_names_are_plain_strings_and_old_objects_still_read():
    from modules.llm_assist import final_stage

    member = {"provided_name": "Doe Jane", "provided_dob": "1950-01-02"}
    text = "Patient: Doe Jane DOB 01/02/1950"
    for names in (["Doe Jane"], [{"value": "Doe Jane", "line": "Patient: Doe Jane"}]):
        res = final_stage.check_member({"names": names, "dobs": ["1950-01-02"], "confidence": 0.9}, {}, member, text)
        assert res["match"] is True and res["dob"] == "1950-01-02"


def test_page_type_leaf_is_one_of_the_taxonomy_paths():
    """2026-12-15 (user): the schema lists the valid paths; a path outside the taxonomy does not fit."""
    from modules.llm_assist import prompts

    model = schemas.model_for(["page_type"])
    leaf = schemas.response_format(model)["json_schema"]["schema"]["properties"]["leaf"]
    assert set(leaf["enum"]) == set(prompts.page_type_paths())
    ok = {"leaf": prompts.page_type_paths()[0], "encounter_type": None, "encounter_confidence": None,
          "confidence": 0.9, "reason": "r"}
    assert schemas.validate(model, ok)[1] is None
    assert schemas.validate(model, {**ok, "leaf": "Made Up > Path"})[1] is not None


def test_rejected_and_failed_calls_are_counted():
    """2026-12-15 (user: "Can we maintain how many rejects as well?")."""
    from apps.worker import usage

    usage.take_llm(9901)
    for outcome in ("ok", "ok", "rejected", "failed"):
        usage.add_llm_call(9901, "gpt-5-mini", {"in": 10, "out": 2}, page_id=1, modules=("member",), outcome=outcome)
    row = usage.build({"chart_id": 9901}, {}, usage.take_llm(9901))
    entry = row["llm_usage"]["gpt-5-mini"]
    assert (entry["calls"], entry["rejected"], entry["failed"]) == (4, 1, 1)
