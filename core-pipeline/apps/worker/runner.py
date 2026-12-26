"""Pipeline orchestrator.

Runs the phase-1 stages in order and recomputes chart status after each one.

Two behaviours worth knowing:

* **Resumable.** Each stage asks ``pages_needing_stage`` which pages are still
  outstanding and does only those. A chart that died at DOS on page 400 of 500
  re-runs DOS for the pages that never finished — it does not re-OCR the chart
  or re-bill Azure Document Intelligence. ``force=True`` overrides that.

* **Continue-on-stage-failure is deliberate off.** A stage that raises aborts the
  chain, because every later stage reads what the failed one produced. Per-page
  failures are different: those are recorded on the page and the stage carries
  on, so one unreadable page does not stop a 500-page chart.
"""
from __future__ import annotations

import logging
import time
import traceback
from typing import Any, Callable, Optional

from common import memory_profile
from common.db import connect, create_job, get_chart, set_chart_status, update_job
from common.db.chart_status import refresh_chart_status
from apps.worker.stages._support import stage_label
# Each stage runner lives next to its engine in module/<module>/.
# OpenCV's own thread pool off process-wide before any stage runs (heap corruption on
# the VM with page threads in OpenCV at once; 2026-11-01).
import modules.image_preprocess._cv2  # noqa: E402,F401
from modules.blank_junk import stage as blank_junk_classify
from modules.dos import stage as dos_extract
from modules.image_preprocess import rotation_stage
from modules.image_preprocess import stage as quality_rotation_hw
from modules.member import stage as member_extract_verify
from modules.ocr import stage_final1 as ocr_final1_docling
from modules.ocr import stage_final2 as ocr_final2_azure
from modules.ocr import stage_prelim as ocr_prelim_tesseract
from modules.extraction import stage as kv_extract
from modules.ocr import stage_section_headers as section_headers
from modules.page_classify import stage as page_subtype
from modules.continuity import stage as continuity
from modules.continuity import dup_stage
from modules.imaging_final import stage as imaging_final
from modules.member import decision_stage as member_decision
from modules.llm_assist import encounter_stage as llm_encounter
from modules.llm_assist import final_stage as llm_final
from modules.llm_assist import page_type_stage as llm_page_type
from modules.sequencing import stage as page_sequencing
from apps.worker.stages.utilities.download_blob import run_download

logger = logging.getLogger(__name__)

StageFn = Callable[..., Any]

# (stage_name, pass_no, callable). Order matches pipeline_stage.seq; that table
# is the source of truth for progress reporting, this list for execution.
STAGE_CHAIN: list[tuple[str, int, StageFn]] = [
    # The 14-stage flow (2026-12-06, Overview step 10): 1-2 rotation + quality, 3 OCR (Tesseract +
    # Docling), 4 Azure + readability + section headers, 6 blank / junk (one pass), 7 key / value
    # (kv_extract, member extraction, DOS), 8 page type + encounter model, 9 LLM, 10 continuity
    # (duplicates, Progress Note sections, encounter type; the encounter_type stage is retired),
    # 11 sequencing, 12-13 final + member decision + chart quality; 14 cost is page_usage per run.
    # Two dependencies keep the run order off the numbering: blank / junk reads kv_extract's
    # signatures (so kv_extract runs first), and DOS reads the page type (so it runs after it).
    # Rotation runs FIRST so every OCR pass reads an upright page. It needs no
    # OCR output of its own — it works from pixels — and a 90-degree page OCRs
    # badly in all three engines, so measuring before correcting was costing
    # accuracy on every rotated scan. Its own stage since 2026-12-06 (with the
    # rotation LLM for R1 pages); the quality stage then reads the upright page.
    ("rotation", 1, rotation_stage.run),
    ("ocr_quality", 1, quality_rotation_hw.run),
    ("ocr_prelim", 1, ocr_prelim_tesseract.run),
    # 2026-12-06 (user; Overview stage 3): one OCR step -- Docling right after Tesseract, no
    # blank / junk pass between them (blank / junk is one pass on the final text since 2026-12-06).
    ("ocr_final1", 1, ocr_final1_docling.run),
    ("ocr_final2", 1, ocr_final2_azure.run),
    ("section_headers", 1, section_headers.run),
    ("kv_extract", 1, kv_extract.run),
    ("blank_junk", 2, blank_junk_classify.run_pass2),
    ("member_verify", 1, member_extract_verify.run),
    # Page type before DOS: DOS reads the Extracted sub-type for default-date
    # and non-encounter pages. Neither reads the other's output otherwise.
    ("page_subtype", 1, page_subtype.run),
    ("dos_extract", 1, dos_extract.run),
    # 2026-12-12 (user; overhaul doc stage 5): the low-confidence page types go to the LLM before
    # continuity, which reads page types (replaces the one LLM stage, llm_assist). Rotation,
    # readability and blank / junk ask their own LLM inside their stages; member, DOS and signature
    # questions wait in the page's cart for llm_final.
    ("llm_page_type", 1, llm_page_type.run),
    # 2026-12-19 (user: "sequencing before continuity as it may be impacted"): the suggested page order, on the
    # Extracted values; continuity then reads the pages in that order.
    ("page_sequencing", 1, page_sequencing.run),
    # After page type, DOS and LLM assist: it reads them and carries them across a document.
    ("continuity", 1, continuity.run),
    # 2026-12-12 (user; overhaul doc 6a): duplicates after continuity, in their own stage; a
    # duplicate joins its original's document.
    ("duplicates", 1, dup_stage.run),
    # Reads every stage above and writes each field's Final value (no LLM answer, 2026-12-12).
    ("imaging_final", 1, imaging_final.run),
    # 2026-12-12 (user; overhaul doc stages 8-9): Final (LLM) -- one call per page in doubt (the held
    # cart and the final checks), then one text call per chart for page types that break their encounter.
    ("llm_final", 1, llm_final.run),
    ("llm_encounter", 1, llm_encounter.run),
    # 2026-12-12 (user: "Chart member decision ... should run on final_llm values"): last, on Final (LLM).
    # Page sequencing moved before continuity (2026-12-19, user).
    ("member_decision", 1, member_decision.run),
]

STAGE_NAMES = [f"{name}:{pass_no}" for name, pass_no, _ in STAGE_CHAIN]


def done_message(progress: dict[str, Any], chain: list[Any], index: int) -> str:
    """The line after a stage (2026-12-08, user: "Not able to understand a log"): the stage the
    chain runs next, and -- when one is behind -- the first stage of this run, up to the one just
    done, that still has pages not finished. (It used to print ``next=<that stage>``, which read
    as if the chain went back.)"""
    after = chain[index] if index < len(chain) else None
    line = f"done - next: {stage_label(after[0], after[1])}" if after else "done - last stage"
    position = {(entry[0], entry[1]): i for i, entry in enumerate(chain)}
    for stage in progress.get("stages") or []:
        at = position.get((stage.get("stage"), stage.get("pass_no")))
        if at is None or at >= index or stage.get("complete"):
            continue
        total, failed = int(stage.get("total") or 0), int(stage.get("failed") or 0)
        open_pages = total - int(stage.get("done") or 0) - failed
        line += (f"; {stage_label(stage['stage'], stage['pass_no'])}: {open_pages} of {total} page(s) not finished"
                 + (f", {failed} failed" if failed else ""))
        break
    return line


def resolve_stage(token: str) -> int:
    """Index into STAGE_CHAIN for a stage token, or raise ValueError.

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
        only = [chain_pass for chain_name, chain_pass, _ in STAGE_CHAIN if chain_name == name]
        if len(only) == 1:
            pass_no = only[0]
    for index, (chain_name, chain_pass, _) in enumerate(STAGE_CHAIN):
        if chain_name == name and chain_pass == pass_no:
            return index
    raise ValueError(
        f"unknown stage {token!r} — known: {', '.join(STAGE_NAMES)}"
    )


def _clear_for_rerun(
    chart_id: int, chart_name: str, *, keep_ocr: bool, keep_quality: bool = False
) -> dict[str, Any]:
    """Clear DB results and workspace outputs so a full re-run starts clean.

    ``pages/`` is always kept (``skip_page_download=false`` clears it at intake).
    ``keep_ocr`` (skip_ocr) also keeps ``ocr/`` and ``ocr_results``.
    """
    from common.db import clear_chart_outputs
    from common.db.paths import clear_chart_subdirs

    with connect() as conn:
        db_rows = clear_chart_outputs(conn, chart_id, keep_ocr=keep_ocr, keep_quality=keep_quality)
    subdirs = ("imaging", "corrected-pages") if keep_ocr else ("ocr", "imaging", "corrected-pages")
    files = clear_chart_subdirs(chart_name, subdirs)
    logger.info(
        "Re-run %s: cleared DB %s and files %s (kept pages/%s)",
        chart_name,
        db_rows or "{}",
        files or "{}",
        " + ocr/" if keep_ocr else "",
    )
    return {"db": db_rows, "files": files, "kept_ocr": keep_ocr}


KEEP_ON_RERUN = ("pages", "ocr")


def _clear_working_folder(chart_name: str) -> int:
    """Delete everything in the chart's working folder except pages/ and ocr/. Returns the entries removed."""
    import shutil

    from common.config import chart_dir

    folder = chart_dir(chart_name)
    removed = 0
    if not folder.is_dir():
        return 0
    for entry in folder.iterdir():
        if entry.name in KEEP_ON_RERUN:
            continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            removed += 1
        except OSError as exc:
            logger.warning("%s not removed for %s: %s", entry.name, chart_name, exc)
    logger.info("Rerun chart %s: kept pages/ and ocr/, cleared %d other entr%s", chart_name, removed,
                "y" if removed == 1 else "ies")
    return removed


def _clear_llm_records(chart_name: str, stage: str) -> None:
    """Drop ``stage``'s rows from staging/llm_checks.csv (and llm_assist.csv), llm_answers.json and llm_usage.csv."""
    from common import llm_answers, llm_checks, llm_usage

    try:
        llm_checks.record(chart_name, stage, [])
        llm_answers.record(chart_name, stage, {})
        llm_usage.drop_step(chart_name, stage)
    except Exception as exc:  # noqa: BLE001 - housekeeping never stops a stage
        logger.warning("old LLM records of %s not cleared for %s: %s", stage, chart_name, exc)


def run_pipeline_for_chart(
    chart_id: int,
    *,
    force: bool = True,
    only: Optional[list[str]] = None,
    through: Optional[str] = None,
    skip_ocr: Optional[bool] = None,
    redownload_pages: bool = False,
) -> dict[str, Any]:
    """Run the stage chain for one chart.

    Two independent ways to run less than the whole chain:

    * ``through="ocr_final2"`` runs the chain from the top and stops after that
      stage — "everything up to here".
    * ``only=["dos_extract"]`` runs just those stages, whatever came before.
      Useful when an earlier stage's output is already on disk and only the
      last step changed.

    They compose: ``through`` bounds the chain, ``only`` filters within it.
    Neither disturbs the recorded progress of the stages it does not run.

    ``skip_ocr`` overrides the ``SKIP_OCR`` env for this run (``None`` = env).
    With ``skip_ocr`` active and ``force=false``: reuse OCR artifacts, always
    refresh quality, and **force-re-run every non-OCR stage** (blank/junk,
    headers, member, DOS, codeable, encounter, sequencing). OCR engines only
    re-run for pages gate-delta marks pending (missing artifacts or a
    rotation/HW/quality path change that invalidates reused text).

    Before stages run, ``ensure_chart_images`` prefers workspace ``pages/``,
    then hydrates from ``output_path``, then Raw_Input — and does not
    re-download when local pages already exist unless ``redownload_pages``.
    """
    stop_at = resolve_stage(through) if through else None
    from common.ist import now_ist

    from apps.worker import run_stats

    run_started = now_ist()
    with connect() as conn:
        chart = get_chart(conn, chart_id)
        if not chart:
            raise RuntimeError(f"chart_id={chart_id} not found")
        if not force:
            from common.db import clear_stuck_processing

            stuck = clear_stuck_processing(conn, chart_id)
            if stuck:
                logger.info(
                    "Resume chart %s: cleared %d stuck processing page-stage row(s)",
                    chart["chart_name"],
                    stuck,
                )
        job_id = create_job(
            conn, chart_id=chart_id, stage_name="pipeline_full", status="running"
        )
        update_job(conn, job_id, started=True)
        # 2026-11-21 (user): processing from the run's start -- the stage rows an earlier run left
        # read "completed" until the first stage of this run finished.
        first = next(((n, pno) for n, pno, _fn in STAGE_CHAIN if not only or n in only or f"{n}:{pno}" in only),
                     STAGE_CHAIN[0][:2])
        progress = refresh_chart_status(conn, chart_id, running=first)

    # 2026-12-20 (user: "I want staging also to be cleared ... on rerun"; "just pages and ocr survive?"): a run of the
    # whole chain keeps only the chart's pages/ and ocr/ folders; staging/, imaging/, corrected-pages/, debug/ and
    # anything else an earlier run wrote are deleted, so nothing old is read or shown again (the rotation stage
    # writes corrected pages before any OCR is reused). A run of chosen stages (``only``) keeps everything: those
    # stages read the earlier stages' files; their own LLM rows are cleared as each starts (_clear_llm_records).
    if not only:
        _clear_working_folder(chart["chart_name"])

    from common.logging_setup import (
        reset_current_chart,
        reset_current_stage,
        set_current_chart,
        set_current_stage,
    )
    from apps.worker.stages.utilities.download_blob import ensure_chart_images

    chart_token = set_current_chart(chart["chart_name"])
    from apps.worker.jobs.outputs_cleanup import mark_chart_used

    mark_chart_used(chart["chart_name"])  # the outputs purge counts days from here
    try:
        image_info = ensure_chart_images(
            chart["chart_name"],
            chart_id=chart_id,
            blob_container=chart.get("blob_container"),
            blob_path=chart.get("blob_path"),
            output_path=chart.get("output_path"),
            force_redownload_pages=redownload_pages,
            register=True,
            source=chart.get("source") or "blob",
            run_id=chart.get("run_id"),
            batch_id=chart.get("batch_id"),
        )
    except Exception as exc:
        with connect() as conn:
            set_chart_status(conn, chart_id, "failed")
            update_job(
                conn,
                job_id,
                status="failed",
                error_message=str(exc),
                completed=True,
            )
        run_stats.record(chart, {}, started=run_started, ended=now_ist(),
                         status="failed", only=only, through=through, error=str(exc))
        reset_current_chart(chart_token)
        raise

    try:
        wanted = set(only or [])
        # Only a whole-chain run rebuilds the chart; `only` / `through` runs read
        # what earlier stages left, so they must not clear it.
        full_run = not wanted and stop_at is None
        chain = STAGE_CHAIN if stop_at is None else STAGE_CHAIN[: stop_at + 1]
        results: dict[str, Any] = {
            "chart_id": chart_id,
            "chart_name": chart["chart_name"],
            "stages": {},
            "skipped_stages": [],
            "progress": progress,
            "images": {
                "source": image_info.get("image_source"),
                "page_count": image_info.get("page_count"),
                "pages_reused": image_info.get("pages_reused"),
                "pages_downloaded": image_info.get("pages_downloaded"),
            },
        }
        if stop_at is not None:
            results["through"] = STAGE_NAMES[stop_at]
            # The stages past the stop are not failures and not "skipped by filter"
            # either — they were never in scope. Naming them keeps a partial run
            # distinguishable from a chain that died early.
            results["not_run"] = STAGE_NAMES[stop_at + 1 :]
            through_stage = set_current_stage(stage_label(*STAGE_CHAIN[stop_at][:2]))
            logger.info(
                "running through — %d of %d stage(s)",
                len(chain), len(STAGE_CHAIN),
            )
            reset_current_stage(through_stage)

        total_stages = len(chain)
        skip_ocr_active = False
        ocr_hydrated = False
        final1_refreshed = False
        adaptive_gates = False
        old_gates: dict[int, Any] = {}
        old_presence: dict[int, Any] = {}
        gate_delta_applied = False

        from common.config import SKIP_OCR
        from modules.ocr.reuse import apply_skip_ocr, should_skip_ocr_stages

        skip_requested = (SKIP_OCR if skip_ocr is None else bool(skip_ocr)) and not force
        # 2026-12-10 (user: "rerun makes the status in progress and doesn't complete it"): an `only`
        # run with no OCR-side stage in it (the rerun API: kv_extract .. imaging_final) leaves quality
        # and OCR alone. It used to re-measure quality anyway, gate-delta reopened OCR pages, the OCR
        # stages were filtered out, and their pending rows held the chart "processing" for good.
        # Its own stages still reprocess every page, as under skip_ocr.
        ocr_side = {"rotation", "ocr_quality", "ocr_prelim", "ocr_final1", "ocr_final2", "section_headers"}
        reprocess_all = False
        if skip_requested and wanted and not any(token.split(":", 1)[0] in ocr_side for token in wanted):
            skip_requested, skip_ocr, reprocess_all = False, False, True
        will_reuse_ocr = should_skip_ocr_stages(
            chart_name=chart["chart_name"],
            chart_id=chart_id,
            force=force,
            skip_ocr=skip_ocr,
        )
        force_quality_for_skip = False

        # skip_ocr always refreshes quality/rotation/corrected-pages.
        if skip_requested:
            force_quality_for_skip = True
            from apps.worker.stages.utilities.gate_delta import snapshot_gates, snapshot_ocr_presence

            with connect() as conn:
                old_gates = snapshot_gates(conn, chart_id)
                old_presence = snapshot_ocr_presence(conn, chart_id)

            # After the snapshot, so gate-delta still sees the old rotation.
            if full_run:
                results["cleared"] = _clear_for_rerun(
                    chart_id, chart["chart_name"], keep_ocr=True
                )

            if will_reuse_ocr:
                results["ocr_reuse"] = apply_skip_ocr(chart_id, chart["chart_name"])
                ocr_hydrated = True
                if (results["ocr_reuse"] or {}).get("source") == "none":
                    will_reuse_ocr = False
                    logger.info(
                        "skip_ocr for chart %s — no OCR to reuse; engines will "
                        "run after quality",
                        chart["chart_name"],
                    )
                else:
                    skip_ocr_active = True
                    adaptive_gates = True
                    logger.info(
                        "skip_ocr for chart %s — reuse OCR; re-run quality + "
                        "all non-OCR stages",
                        chart["chart_name"],
                    )
            else:
                logger.info(
                    "skip_ocr for chart %s — no OCR on disk/Processed/DB; "
                    "quality then full OCR",
                    chart["chart_name"],
                )
        elif full_run and force:
            results["cleared"] = _clear_for_rerun(
                chart_id, chart["chart_name"], keep_ocr=False
            )

        # MEMORY_PROFILE=true: RAM per stage and for the chart (common/memory_profile.py); off = no-op.
        chart_memory = memory_profile.begin(chart["chart_name"], "chart", pages=chart.get("page_count"))
        for index, (name, pass_no, fn) in enumerate(chain, start=1):
            key = f"{name}:{pass_no}"
            # Under skip_ocr, quality always runs even when `only` omits it.
            if (
                wanted
                and key not in wanted
                and name not in wanted
                and not (force_quality_for_skip and name == "ocr_quality")
            ):
                results["skipped_stages"].append(key)
                continue

            # 2026-12-20 (user: "do we no longer delete the older files and write again? ... using the older values
            # still"): the stage's LLM checks, answers and usage from an earlier run are cleared before it runs, so
            # what it does not ask this time (or no longer asks at all, like continuity) cannot linger.
            _clear_llm_records(chart["chart_name"], name)
            label = stage_label(name, pass_no)
            stage_token = set_current_stage(label)
            # 2026-12-26 (user: "the status on the UI should show accurate"): the chart shows the stage that is
            # running -- it used to be written only after a stage ended, so the UI showed the stage before.
            try:
                with connect() as conn:
                    set_chart_status(conn, chart_id, "processing", current_stage=name, current_pass=pass_no)
            except Exception:  # noqa: BLE001 - a status write must not stop the run
                logger.warning("could not record the running stage %s", label, exc_info=True)
            stage_started = time.monotonic()
            stage_memory = memory_profile.begin(chart["chart_name"], key, pages=chart.get("page_count"))
            try:
                # Always re-measure quality under skip_ocr; with reuse, gate-delta
                # reopens only pages whose path changed.
                if (
                    (adaptive_gates or force_quality_for_skip)
                    and name == "ocr_quality"
                    and not gate_delta_applied
                ):
                    logger.info(
                        "starting (%d of %d) — force quality",
                        index, total_stages,
                    )
                    results["stages"][key] = fn(chart_id, force=True)
                    if adaptive_gates:
                        from apps.worker.stages.utilities.gate_delta import apply_adaptive_gate_delta

                        with connect() as conn:
                            plan = apply_adaptive_gate_delta(
                                conn,
                                chart_id,
                                old_gates=old_gates,
                                old_presence=old_presence,
                            )
                        results["gate_delta"] = {
                            "pages_reopened": len(plan.reasons),
                            "reasons": {str(k): v for k, v in plan.reasons.items()},
                            "force_prelim": sorted(plan.force_prelim),
                            "force_final1": sorted(plan.force_final1),
                            "force_final2": sorted(plan.force_final2),
                            "invalidate": {
                                f"{s}:{p}": sorted(pids)
                                for (s, p), pids in plan.invalidate.items()
                            },
                        }
                        logger.info(
                            "done — gate-delta reopened %d page(s)",
                            len(plan.reasons),
                        )
                    else:
                        logger.info("done — quality refreshed (OCR will re-run)")
                    gate_delta_applied = True
                    with connect() as conn:
                        progress = refresh_chart_status(conn, chart_id, running=(name, pass_no))
                    results["progress"] = progress
                    continue

                if name in {"ocr_prelim", "ocr_final1", "ocr_final2"}:
                    if not ocr_hydrated:
                        skip_ocr_active = should_skip_ocr_stages(
                            chart_name=chart["chart_name"],
                            chart_id=chart_id,
                            force=force,
                            skip_ocr=skip_ocr,
                        )
                        if skip_ocr_active:
                            results["ocr_reuse"] = apply_skip_ocr(
                                chart_id, chart["chart_name"]
                            )
                            if (results["ocr_reuse"] or {}).get("source") == "none":
                                skip_ocr_active = False
                        ocr_hydrated = True
                    if (
                        name == "ocr_final1"
                        and skip_ocr_active
                        and not final1_refreshed
                    ):
                        from modules.ocr.reuse import reopen_final1_for_hq_pages

                        reopened = reopen_final1_for_hq_pages(
                            chart_id, chart["chart_name"]
                        )
                        results["final1_refresh"] = reopened
                        final1_refreshed = True
                    refresh_final1 = name == "ocr_final1" and bool(
                        results.get("final1_refresh")
                    )
                    # 2026-11-06 (user): pages an earlier run skipped for Azure (high quality,
                    # pass-1 junk) that the rules now send there get their Final OCR 2.
                    refresh_final2 = False
                    if name == "ocr_final2" and skip_ocr_active:
                        from modules.ocr.reuse import reopen_final2_missing

                        results["final2_refresh"] = reopen_final2_missing(chart_id)
                        refresh_final2 = bool(results["final2_refresh"])
                    if skip_ocr_active and (adaptive_gates or refresh_final1 or refresh_final2):
                        # Per-page: gate-delta, plus high-quality pages whose
                        # earlier Final2 was skipped and whose Final1 has no boxes.
                        logger.info(
                            "starting (%d of %d) — skip_ocr, pending pages only",
                            index, total_stages,
                        )
                        results["stages"][key] = fn(chart_id, force=False)
                        with connect() as conn:
                            progress = refresh_chart_status(conn, chart_id, running=(name, pass_no))
                        results["progress"] = progress
                        logger.info("%s", done_message(progress, chain, index))
                        continue
                    if skip_ocr_active:
                        reason = (results.get("ocr_reuse") or {}).get("source") or "reuse"
                        results["skipped_stages"].append(key)
                        results["stages"][key] = {
                            "skipped": True,
                            "reason": f"skip_ocr_{reason}",
                        }
                        logger.info("skipped — skip_ocr (%s)", reason)
                        if name == "ocr_final2":
                            # 2026-12-12 (user: "rerun is not running all LLM"): the OCR is reused, but
                            # the routing, the readability rule and the readability LLM are redone (no
                            # Azure call) -- the quality refresh above cleared them.
                            from common.db import list_pages
                            from modules.ocr.stage_final2 import readability_only

                            try:
                                with connect() as conn:
                                    chart_pages = list_pages(conn, chart_id)
                                results["stages"][key]["readability"] = readability_only(
                                    chart_id, chart["chart_name"], chart_pages)
                                logger.info("readability redone on reused OCR: %s", results["stages"][key]["readability"])
                            except Exception as exc:  # noqa: BLE001 - one step must not sink the chart
                                logger.warning("readability on reused OCR failed: %s", exc)
                        continue

                # skip_ocr skips OCR engines only — blank/junk and every later
                # stage re-run (force=True). Plain resume keeps force as passed.
                stage_force = True if (skip_requested or reprocess_all) else force
                force_note = ""
                if skip_requested and stage_force:
                    force_note = " — skip_ocr: force non-OCR"
                logger.info(
                    "starting (%d of %d)%s",
                    index, total_stages, force_note,
                )
                results["stages"][key] = fn(chart_id, force=stage_force)
                with connect() as conn:
                    progress = refresh_chart_status(conn, chart_id, running=(name, pass_no))
                results["progress"] = progress
                logger.info("%s", done_message(progress, chain, index))
            except Exception as exc:  # noqa: BLE001 -- one stage must not sink the chart
                # 2026-11-21 (user): a stage that raises (a one-page chart whose only page is junk
                # left a later stage nothing to read) no longer stops the chain: the error is
                # recorded, the later stages run (codability, final values), and the chart ends
                # needs_review rather than failed.
                # 2026-12-20 (VM log "failed ...: 0"): the exception's type and the traceback at ERROR level -- a bare
                # KeyError printed only "0".
                logger.error("stage %s failed for chart %s: %s: %s -- continuing with the next stage\n%s",
                             key, chart["chart_name"], type(exc).__name__, exc, traceback.format_exc())
                results.setdefault("stage_errors", {})[key] = f"{type(exc).__name__}: {exc}"[:500]
                results["stages"][key] = {"error": f"{type(exc).__name__}: {exc}"[:500]}
                with connect() as conn:
                    progress = refresh_chart_status(conn, chart_id, running=(name, pass_no))
                results["progress"] = progress
            finally:
                memory_profile.end(stage_memory, error=(results.get("stage_errors") or {}).get(key, ""))
                reset_current_stage(stage_token)
                # Monitoring (run_usage.stage_seconds): every stage that ran, skipped ones excluded.
                if key not in results["skipped_stages"]:
                    spent = results.setdefault("stage_seconds", {})
                    spent[key] = round(spent.get(key, 0.0) + time.monotonic() - stage_started, 1)

        memory_profile.end(chart_memory, error="; ".join(results.get("stage_errors") or {}))
        with connect() as conn:
            progress = refresh_chart_status(conn, chart_id)
            errors = results.get("stage_errors") or {}
            if errors and progress.get("status") in {"completed", "processing", "failed"}:
                # A stage errored: not failed (the chain ran on), but not silently completed either.
                set_chart_status(conn, chart_id, "needs_review",
                                 current_stage=progress.get("current_stage"),
                                 current_pass=progress.get("current_pass"))
                progress["status"] = "needs_review"
            update_job(conn, job_id, status="completed", completed=True,
                       **({"error_message": "; ".join(f"{k}: {v}" for k, v in errors.items())[:2000]}
                          if errors else {}))

        results["progress"] = progress
        results["status"] = progress.get("status")
        run_stats.record(chart, results, started=run_started, ended=now_ist(),
                         status=str(results["status"] or "completed"), only=only, through=through)
        return results

    except Exception as exc:
        logger.error("Pipeline failed for chart %s: %s", chart["chart_name"], exc)
        logger.debug(traceback.format_exc())
        with connect() as conn:
            progress = refresh_chart_status(conn, chart_id)
            # refresh_chart_status only sees page-level state; a stage that blew
            # up before touching any page would otherwise leave the chart
            # looking merely "processing".
            set_chart_status(
                conn,
                chart_id,
                "failed",
                current_stage=progress.get("current_stage"),
                current_pass=progress.get("current_pass"),
            )
            update_job(
                conn, job_id, status="failed", error_message=str(exc), completed=True
            )
        results["status"] = "failed"
        results["progress"] = progress
        results["error"] = str(exc)
        run_stats.record(chart, results, started=run_started, ended=now_ist(),
                         status="failed", only=only, through=through, error=str(exc))
        raise
    finally:
        # 2026-12-26: the chart's cached documents, garbage and freed heap go back now (common/memory_release.py).
        from common import memory_release

        memory_release.after_chart(str(chart.get("chart_name") or ""), chart.get("page_count"))
        reset_current_chart(chart_token)


def ingest_and_run(
    *,
    blob_container: Optional[str] = None,
    blob_path: Optional[str] = None,
    local_path: Optional[str] = None,
    chart_name: Optional[str] = None,
    run_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    run_pipeline: bool = True,
    force: bool = True,
    only: Optional[list[str]] = None,
    through: Optional[str] = None,
    skip_ocr: Optional[bool] = None,
    redownload_pages: bool = False,
    skip_db_write: bool = False,
) -> dict[str, Any]:
    """Fetch one chart's pages into the workspace, then run the chain on it.

    The source is either a blob prefix or a local directory; both end with the
    pages under outputs/charts/<chart>/pages as 1.jpg, 2.jpg …, so everything
    downstream is identical either way. This is the whole of what /api/charts/run
    does, and what batch calls once per folder.

    Page images prefer the workspace; missing ones hydrate from output_path then
    Raw_Input. OCR/imaging are not fetched here — stages reconstruct them
    (or ``skip_ocr`` reuses OCR artifacts). ``force`` reprocesses stages without
    wiping ``pages/``; ``redownload_pages`` is the escape hatch to re-fetch images.

    ``skip_db_write`` / test mode runs against an in-memory store (no Postgres)
    and writes the workspace under ``outputs/charts/<chart>-test``. Local path
    only — blob sources are rejected.
    """
    if bool(blob_path) == bool(local_path):
        raise ValueError("Provide exactly one of blob_path (+ blob_container) or local_path")
    if skip_db_write and not local_path:
        raise ValueError("test_mode / skip_db_write requires local_path (no Postgres / blob)")

    from common.db import (
        disable_skip_db_write,
        enable_skip_db_write,
        is_skip_db_write,
        test_chart_name,
    )
    from common.db.path_ids import resolve_run_batch
    from common.logging_setup import reset_current_chart, set_current_chart
    from pathlib import Path as _Path

    # Own the memory store only when we turned it on (batch may enable once).
    owned_memory = False
    if skip_db_write and not is_skip_db_write():
        enable_skip_db_write(reset=True)
        owned_memory = True
    elif skip_db_write:
        enable_skip_db_write(reset=False)

    # Bind the folder name as early as possible so intake/download lines show it.
    hint = (chart_name or "").strip()
    if not hint and local_path:
        hint = _Path(local_path).name
    elif not hint and blob_path:
        hint = _Path(str(blob_path).rstrip("/")).name
    if skip_db_write and hint:
        hint = test_chart_name(hint)
        chart_name = hint
    chart_token = set_current_chart(hint or None)

    run_id, batch_id = resolve_run_batch(
        run_id, batch_id, blob_path, local_path, blob_container
    )

    # Intake resets results only for a whole-chain run; `only` / `run_through`
    # read what earlier stages left in the DB.
    intake_reset = force and not only and not through

    try:
        if local_path:
            from apps.worker.stages.utilities.download_blob import import_local_folder

            intake = import_local_folder(
                local_path,
                chart_name=chart_name,
                force=intake_reset,
                redownload_pages=redownload_pages,
                run_id=run_id,
                batch_id=batch_id,
            )
            out: dict[str, Any] = {
                "chart_id": intake["chart_id"],
                "chart_name": intake["chart_name"],
                "page_count": intake["page_count"],
                "source": intake["source"],
                "imported": intake["imported"],
            }
        else:
            if not blob_container:
                raise ValueError("blob_container is required with blob_path")
            download = run_download(
                blob_container=blob_container,
                blob_path=blob_path,
                run_id=run_id,
                batch_id=batch_id,
                force=intake_reset,
                redownload_pages=redownload_pages,
            )
            out = {
                "chart_id": download["chart_id"],
                "chart_name": download["chart_name"],
                "page_count": download["page_count"],
                "source": f"{blob_container}/{blob_path}",
                "image_source": download.get("image_source"),
            }

        # Prefer the registered chart name once intake finishes.
        set_current_chart(out.get("chart_name") or hint or None)

        if run_pipeline:
            out["pipeline"] = run_pipeline_for_chart(
                out["chart_id"],
                force=force,
                only=only,
                through=through,
                skip_ocr=skip_ocr,
                redownload_pages=False,  # intake already ensured images
            )
        if skip_db_write:
            out["skip_db_write"] = True
        return out
    finally:
        reset_current_chart(chart_token)
        if owned_memory:
            disable_skip_db_write()
