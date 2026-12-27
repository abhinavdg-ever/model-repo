"""The stage names and their order, with no stage code (2026-12-27, review: the orchestrator API imported every
stage module -- OpenCV, Tesseract, NumPy, Pandas -- just to know the names). runner.STAGE_CHAIN pairs each with its
function and checks the order matches; the API reads only this module, so its image needs no worker packages."""
from __future__ import annotations

STAGES: list[tuple[str, int]] = [
    ("rotation", 1),
    ("ocr_quality", 1),
    ("ocr_prelim", 1),
    ("ocr_final1", 1),
    ("ocr_final2", 1),
    ("section_headers", 1),
    ("kv_extract", 1),
    ("blank_junk", 2),
    ("member_verify", 1),
    ("page_subtype", 1),
    ("dos_extract", 1),
    ("llm_page_type", 1),
    ("page_sequencing", 1),
    ("continuity", 1),
    ("duplicates", 1),
    ("imaging_final", 1),
    ("llm_final", 1),
    ("llm_encounter", 1),
    ("member_decision", 1),
]

STAGE_NAMES = [f"{name}:{pass_no}" for name, pass_no in STAGES]


def resolve_stage(token: str) -> int:
    """Index into STAGES (= STAGE_CHAIN) for a stage token, or raise ValueError.

    Accepts "blank_junk:2" for an explicit pass and "dos_extract" for pass 1 —
    the same spelling `only` takes, so callers learn one vocabulary, not two.
    A bare name of a stage the chain runs once names that stage ("blank_junk",
    one pass stored as pass 2 since 2026-12-06); a pass that does not exist
    ("blank_junk:1") is an error the caller sees immediately.
    """
    token = (token or "").strip()
    if not token:
        raise ValueError("empty stage name")
    if ":" in token:
        name, _, raw_pass = token.partition(":")
        try:
            pass_no = int(raw_pass)
        except ValueError:
            raise ValueError(
                f"unknown stage {token!r} — pass must be a number, e.g. blank_junk:2"
            ) from None
    else:
        name, pass_no = token, 1
        # 2026-12-06: a bare name of a stage the chain has once (blank_junk, one pass since then)
        # names that stage, whatever its pass.
        only = [chain_pass for chain_name, chain_pass in STAGES if chain_name == name]
        if len(only) == 1:
            pass_no = only[0]
    for index, (chain_name, chain_pass) in enumerate(STAGES):
        if chain_name == name and chain_pass == pass_no:
            return index
    raise ValueError(
        f"unknown stage {token!r} — known: {', '.join(STAGE_NAMES)}"
    )
