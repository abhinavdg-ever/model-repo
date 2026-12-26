"""Handwritten signatures on the page image, and the signer printed next to them.

Ported 2026-12-05 (user) from the standalone Extraction tool (Electronic_Signature/handwritten.py);
imports and model paths adapted (util.config: Signature_Model_Path = models/signature_detr,
Reread_OCR_Models = models/rapidocr). Detector: tech4humans/conditional-detr-50-signature-detector.

A signed page often has no 'Signed by' phrase: the provider signs by hand and the name (and the
date) is printed just below the signature or on its right ('[signature]  Daina I Antonsanti
Colon, MD', 'Signed [signature] Rajinder Grover on 6/13/2025 at 11:12 AM'). A small object
detector (config.Signature_Model_Path, tech4humans/conditional-detr-50-signature-detector) looks
for signatures only where the text ends (text_end): the last TEXT_END_FRAC of the text's height
and a margin below it, never the rest of the image. The words around each signature then give the
signer and the date, read with the e-signature name rules (electronic_signature/extract.py).

  - Where the text ends: rows that are a keyboard or a viewer's toolbar ('F5 PrtSc Home', '100%')
    are not text. The page OCR often stops just above a signature (it reads the ink as a picture
    and skips the printed name with it), so the margin below the last word is generous.
  - Name: printed below the signature first, then right of it, then just above it; the nearest
    wins and a credential (MD, NP, ...) breaks a tie. A name needs a credential or the person
    model's support, and is never the page's patient (Member Name).
  - Second look: when the page OCR has no name around a signature, the small area around it is
    read again (RapidOCR, config.Reread_OCR_Models), and the name is looked for in that reading.
  - A signature line labelled for someone else ('Signature of Patient/Responsible Party',
    'Patient Signature/Power of Attorney', Guardian, Witness, POA), printed above, beside or below
    the signature, is not a provider's and gives nothing.
  - Date: the nearest plausible date right of or below the signature, else blank.
  - Rows: key 'Handwritten Signature', source 'handwritten'. One is selected (a credentialed name
    first, then one with a date) only when no printed e-signature phrase on the page names a
    signer; otherwise they are candidates only. After a trained version's pick, a selected
    handwritten signer fills the page only when the version picked no signer (fill_after_model).

Without the detector folder nothing here runs and the page's rows are unchanged.
"""

from __future__ import annotations

from common.memory_profile import records_load as _records_load  # MEMORY_PROFILE: RSS each load adds
import logging
import re
from datetime import date
from functools import lru_cache
from math import hypot
from pathlib import Path

from PIL import Image

from ..util import config
from ..util.dates import date_year, find_dates, normalize_date
from ..util.geometry import Box, Word, edge_band, group_lines, median_height, union_boxes
from ..util.model import predict
from ..util.tokens import edit_distance, ordered_tokens

from .extract import AGENT_SOURCE, ESigHit, _parse_name, _printed, split_name_designation

logger = logging.getLogger(__name__)

KEY = "Handwritten Signature"
SOURCE = "handwritten"
SCORE_MIN = 0.5
# Where signatures are looked for: the last part of the text's height, and a margin below it.
TEXT_END_FRAC = 0.40
BELOW_TEXT_FRAC = 0.12
_PERSON_MIN = 0.5
# Words of a signature line's label that make it someone else's signature than the provider's.
_NOT_PROVIDER = frozenset(
    {"patient", "guardian", "witness", "attorney", "poa", "parent", "representative", "member", "responsible",
     "power"}
)
# Rows that are a keyboard or a document viewer's toolbar, not the document's text.
_UI_WORD = re.compile(
    r"(?i)^(?:f\d{1,2}|prtsc|prt|home|end|mode|insert|ins|del|delete|pgup|pgdn|esc|tab|shift|ctrl|"
    r"alt|fn|enter|backspace|caps|lock|\d{1,3}%|\W{1,3}|\d)$"
)
_UI_SHARE = 0.6
# A blank gap this tall (share of the page) between the body and a footer.
_FOOTER_GAP = 0.15
# A detection holding this many OCR words is printed text, not ink.
_MAX_WORDS_INSIDE = 5
# A detection narrower than this share of the page, or less this many times as wide as tall, is
# not a signature (a viewer's hand cursor, an icon).
_MIN_WIDTH = 0.05
# Score a signature needs when the crop is read without padding (a fallback).
_PLAIN_SCORE_MIN = 0.70
_MIN_ASPECT = 1.4
# A name on a line with a birth date or a record label is the patient's (a page footer).
_PATIENT_LINE = re.compile(r"(?i)\b(?:dob|d\.o\.b|birth|mrn|acct|account)\b")
_AGE_LINE = re.compile(r"(?i)\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b.*\b\d{1,3}\s*(?:years?|yrs?|y/?o)\b")
# Re-read words get indexes past any OCR word's.
_REREAD_INDEX = 1_000_000
# A re-read crop is scaled down to this longest side (speed); the printed name stays readable.
_REREAD_SIDE = 1600
# The strip under a signature is small; it is read at (nearly) full resolution.
_STRIP_SIDE = 3200


@lru_cache(maxsize=1)
@_records_load("signature_detector")
def _load():
    """(processor, model), or None when the detector folder is missing or does not load."""
    path = Path(config.Signature_Model_Path)
    if not (path / "config.json").is_file():
        logger.info("no handwritten-signature detector at %s; skipped", path)
        return None
    try:
        import json

        import torch
        from transformers import AutoConfig, AutoImageProcessor, AutoModelForObjectDetection

        processor = AutoImageProcessor.from_pretrained(path)
        # Offline-safe: the trained weights hold the whole model, so no ImageNet backbone is
        # downloaded, and the backbone settings (3 channels, stages 1-4, which are the library's
        # own defaults) are cleared so it is not looked up on the Hub by name ('resnet50').
        settings = json.loads((path / "config.json").read_text(encoding="utf-8"))
        settings["backbone_kwargs"] = {}
        settings["use_pretrained_backbone"] = False
        model_config = AutoConfig.for_model(**settings)
        model = AutoModelForObjectDetection.from_pretrained(path, config=model_config).eval()
        torch.set_grad_enabled(False)
        return processor, model
    except Exception as exc:  # noqa: BLE001 - the run goes on without it
        logger.warning("handwritten-signature detector at %s did not load: %s", path, exc)
        return None


def available() -> bool:
    return _load() is not None


def _document_words(words: list[Word]) -> list[Word]:
    """The page's words without the rows that are a keyboard or a viewer toolbar."""
    kept: list[Word] = []
    for row in group_lines(words):
        ui = sum(1 for word in row if _UI_WORD.match(word.content.strip()))
        if ui < _UI_SHARE * len(row):
            kept.extend(row)
    return kept


def _body_bottom(words: list[Word], page_h: float) -> float | None:
    """Where the body text ends when a footer stands apart under a wide blank gap (a note's last
    page: the signature block mid-page, then only the print stamp at the bottom)."""
    rows = group_lines(words)
    if len(rows) < 3 or page_h <= 0:
        return None
    bottoms = [max(word.box.bottom for word in row) for row in rows]
    tops = [min(word.box.top for word in row) for row in rows]
    # The widest gap between two rows in the lower part of the text.
    gaps = [(tops[at + 1] - bottoms[at], at) for at in range(len(rows) - 1) if at + 1 >= len(rows) // 3]
    if not gaps:
        return None
    gap, at = max(gaps)
    return bottoms[at] if gap >= _FOOTER_GAP * page_h else None


def text_end(words: list[Word], page_w: float, page_h: float) -> Box | None:
    """The part of the page where the document's text ends (page coordinates): the end of the
    whole text and, when a footer stands apart, the end of the body above it too."""
    document = _document_words(words)
    text = union_boxes([word.box for word in document])
    if text is None or text.height() <= 0:
        return None
    top = text.bottom - TEXT_END_FRAC * text.height()
    body = _body_bottom(document, page_h)
    if body is not None:
        top = min(top, body - TEXT_END_FRAC * (body - text.top))
    bottom = min(page_h, text.bottom + BELOW_TEXT_FRAC * page_h) if page_h else text.bottom
    pad = 0.02 * page_w if page_w else 0.0
    return Box(max(0.0, text.left - pad), max(0.0, top), min(page_w or text.right, text.right + pad), bottom)


def detect(image, region: Box, scale: tuple[float, float]) -> list[tuple[float, Box]]:
    """Signature boxes (page coordinates) with their scores, found inside `region` only.
    `scale` converts image pixels to page coordinates (page_w / image width, page_h / image height)."""
    loaded = _load()
    if loaded is None:
        return []
    processor, model = loaded
    sx, sy = scale
    crop_box = (int(region.left / sx), int(region.top / sy), int(region.right / sx), int(region.bottom / sy))
    if crop_box[2] - crop_box[0] < 8 or crop_box[3] - crop_box[1] < 8:
        return []
    crop = image.crop(crop_box)
    # The detector resizes its input to a square: pad the crop to a square first (white), so a
    # wide region does not squash the signatures out of shape. A tall, narrow region can lose a
    # signature that way: when the square pass finds nothing, the crop is read as it is, with a
    # stricter score.
    side = max(crop.width, crop.height)
    square = Image.new("RGB", (side, side), (255, 255, 255))
    square.paste(crop, (0, 0))
    found = _detections(processor, model, square, SCORE_MIN, crop_box, scale, image.width * sx)
    if not found:
        found = _detections(processor, model, crop, _PLAIN_SCORE_MIN, crop_box, scale, image.width * sx)
    return found


def _detections(processor, model, picture, threshold: float, crop_box, scale, page_w: float) -> list[tuple[float, Box]]:
    """Signature boxes found in `picture` (the page crop at crop_box, maybe padded), in page
    coordinates, without marks too small or too square to be a signature."""
    import torch

    sx, sy = scale
    inputs = processor(images=[picture], return_tensors="pt")
    with torch.inference_mode():
        outputs = model(**inputs)
    result = processor.post_process_object_detection(
        outputs, threshold=threshold, target_sizes=[(picture.height, picture.width)]
    )[0]
    found: list[tuple[float, Box]] = []
    for score, box in zip(result["scores"], result["boxes"]):
        left, top, right, bottom = (float(value) for value in box)
        width, height = (right - left) * sx, (bottom - top) * sy
        # A signature is a wide mark; a small square one is a mouse cursor or an icon.
        if width < _MIN_WIDTH * page_w or width < _MIN_ASPECT * height:
            continue
        found.append(
            (
                round(float(score), 4),
                Box((left + crop_box[0]) * sx, (top + crop_box[1]) * sy, (right + crop_box[0]) * sx, (bottom + crop_box[1]) * sy),
            )
        )
    return found


@lru_cache(maxsize=1)
def _reader():
    """RapidOCR on the local weights the Docling OCR step uses, or None when they are missing."""
    root = Path(getattr(config, "Reread_OCR_Models", ""))
    files = {
        "det": root / "PP-OCRv6_det_small.pth",
        "rec": root / "PP-OCRv6_rec_small.pth",
        "cls": root / "ch_ptocr_mobile_v2.0_cls_mobile.pth",
        "keys": root / "ppocrv6_dict.txt",
    }
    if not all(path.is_file() for path in files.values()):
        logger.info("no RapidOCR weights at %s; no second look around signatures", root)
        return None
    try:
        from rapidocr import RapidOCR
        from rapidocr.utils.typings import EngineType

        return RapidOCR(
            params={
                "Det.engine_type": EngineType.TORCH,
                "Cls.engine_type": EngineType.TORCH,
                "Rec.engine_type": EngineType.TORCH,
                "Det.model_path": str(files["det"]),
                "Cls.model_path": str(files["cls"]),
                "Rec.model_path": str(files["rec"]),
                "Rec.rec_keys_path": str(files["keys"]),
            }
        )
    except Exception as exc:  # noqa: BLE001 - the signature is still read from the page OCR
        logger.warning("RapidOCR did not load (%s); no second look around signatures", exc)
        return None


def _reach(signature: Box, line_h: float, page_w: float, page_h: float) -> Box:
    """The area a signer's name or date is printed in: from three lines above the signature to
    four below it, from half its width on the left to well past its right edge."""
    width = max(signature.width(), 4.0 * line_h)
    right = signature.right + max(2.5 * width, 12.0 * line_h)
    return Box(
        max(0.0, signature.left - 0.5 * width),
        max(0.0, signature.top - 3.0 * line_h),
        min(page_w, right) if page_w else right,
        min(page_h, signature.bottom + 4.0 * line_h) if page_h else signature.bottom + 4.0 * line_h,
    )


def reread(image, area: Box, scale: tuple[float, float], side: int = _REREAD_SIDE) -> list[Word]:
    """Words read again from one area of the page image (page coordinates)."""
    engine = _reader()
    if engine is None:
        return []
    sx, sy = scale
    crop_box = (int(area.left / sx), int(area.top / sy), int(area.right / sx), int(area.bottom / sy))
    if crop_box[2] - crop_box[0] < 8 or crop_box[3] - crop_box[1] < 8:
        return []
    crop = image.crop(crop_box)
    shrink = min(1.0, side / max(crop.width, crop.height))
    if shrink < 1.0:
        crop = crop.resize((max(1, int(crop.width * shrink)), max(1, int(crop.height * shrink))))
    result = engine(crop)
    words: list[Word] = []
    for points, text in zip(result.boxes if result.boxes is not None else [], result.txts or []):
        xs = [float(point[0]) / shrink for point in points]
        ys = [float(point[1]) / shrink for point in points]
        left, top = (min(xs) + crop_box[0]) * sx, (min(ys) + crop_box[1]) * sy
        right, bottom = (max(xs) + crop_box[0]) * sx, (max(ys) + crop_box[1]) * sy
        # One line of text per box: split it into words with x-ranges by character count.
        length = max(len(text), 1)
        for match in re.finditer(r"\S+", text):
            words.append(
                Word(
                    index=_REREAD_INDEX + len(words),
                    content=match.group(0),
                    box=Box(
                        left + (right - left) * match.start() / length,
                        top,
                        left + (right - left) * match.end() / length,
                        bottom,
                    ),
                )
            )
    return words


def _gap(left: Box, right: Box) -> float:
    dx = max(0.0, max(left.left, right.left) - min(left.right, right.right))
    dy = max(0.0, max(left.top, right.top) - min(left.bottom, right.bottom))
    return hypot(dx, dy)


def _inside(area: Box, words: list[Word]) -> list[Word]:
    return [word for word in words if area.left <= word.box.cx <= area.right and area.top <= word.box.cy <= area.bottom]


def _someone_else(signature: Box, near: list[Word], line_h: float) -> bool:
    """A signature line's label, printed up to three lines above the signature, beside it or just
    under it, names a patient, guardian, witness or attorney ('Signature of Patient/Responsible
    Party:', 'Patient Signature/Power of Attorney'). A label says 'sign' or 'signature'; a
    sentence about the patient ('Patient instructed to return') is not one."""
    rows = group_lines(
        [word for word in near if signature.top - 3.0 * line_h <= word.box.cy <= signature.bottom + 2.0 * line_h]
    )
    for row in rows:
        parts = [part for word in row for part in re.findall(r"[a-z]+", word.content.casefold())]
        if any(part.startswith("sign") for part in parts) and any(_names_other(part) for part in parts):
            return True
    return False


def _names_other(part: str) -> bool:
    """A label word for someone other than the provider, through OCR slips ('Patent' for
    Patient) or glued to the next word ('SignaturePower')."""
    for listed in _NOT_PROVIDER:
        if part == listed or (len(listed) >= 5 and listed in part):
            return True
        if len(listed) >= 6 and abs(len(part) - len(listed)) <= 1 and edit_distance(part, listed) <= 1:
            return True
    return False


def _same_line(left: Box, right: Box) -> bool:
    """The two boxes overlap vertically by half the shorter one's height."""
    overlap = min(left.bottom, right.bottom) - max(left.top, right.top)
    return overlap >= 0.5 * min(left.height(), right.height())


def _relation(signature: Box, box: Box, line_h: float) -> int:
    """0 below the signature, 1 on its right, 2 above it."""
    if box.top >= signature.cy - 0.3 * line_h and box.left < signature.right + 0.5 * line_h:
        return 0
    if box.left >= signature.right - 0.5 * line_h and box.bottom >= signature.top - line_h:
        return 1
    return 2


def _plausible(raw: str) -> bool:
    year = date_year(raw)
    return year is not None and 2000 <= year <= date.today().year + 1


def _canon(name: str) -> str:
    return " ".join(sorted(re.findall(r"[a-z]{2,}", name.casefold())))


def _same_person(name: str, known: set[str]) -> bool:
    """Two of the name's words are in a signer already on the page ('Jeson Gregorio
    Bcard-Certified' is 'Jeson Gregorio')."""
    words = set(_canon(name).split())
    return any(len(words & set(other.split())) >= 2 or _canon(name) == other for other in known)


def _signer_in(signature: Box, near: list[Word], line_h: float, patients: set[str]) -> ESigHit | None:
    """The provider name (and date) printed among `near` for one signature, or None."""
    tokens, text = ordered_tokens(near)
    if not tokens:
        return None
    raws = predict(text, ["person"])
    found: list[tuple[tuple, str, list[Word]]] = []
    index = 0
    while index < len(tokens):
        name = _parse_name(tokens, index, len(tokens), line_h)
        if name is None:
            index += 1
            continue
        start, end = tokens[name.first].start, tokens[name.last].end
        person = max(
            (float(raw.get("score") or 0) for raw in raws
             if isinstance(raw.get("start"), int) and raw["start"] < end and raw["end"] > start),
            default=0.0,
        )
        printed = _printed(tokens, name, text)
        # Inside a sentence ('Follow up with Rajinder Grover in 7-10 days'): a lowercase word
        # right before the name on its line.
        before = tokens[name.first - 1] if name.first > 0 else None
        in_prose = (
            before is not None
            and abs(before.word.box.cy - tokens[name.first].word.box.cy) <= 0.6 * line_h
            and before.text[:1].islower()
            and before.text.isalpha()
        )
        name_cy = tokens[name.first].word.box.cy
        row_text = " ".join(word.content for word in near if abs(word.box.cy - name_cy) <= 0.6 * line_h)
        next_text = " ".join(word.content for word in near if 0.6 * line_h < word.box.cy - name_cy <= 1.6 * line_h)
        # The patient's own block: a record label on the name's row, or a birth date and age on the
        # row under it ('Rogers Timothy' over '11/17/1942 71 years M').
        patient_line = bool(_PATIENT_LINE.search(row_text)) or bool(_AGE_LINE.search(next_text))
        if (
            (name.has_credential or person >= _PERSON_MIN)
            and _canon(printed) not in patients
            and not in_prose
            and not patient_line
        ):
            at = [tokens[pos].word for pos in range(name.first, name.last + 1)]
            box = union_boxes([word.box for word in at])
            lines_away = round(_gap(signature, box) / line_h)
            rank = (_relation(signature, box, line_h), lines_away, not name.has_credential)
            found.append((rank, printed, at))
        index = name.last + 1
    if not found:
        return None
    rank, printed, at = min(found, key=lambda item: item[0])
    # As the printed e-signature rows here: provider_name as printed (credential included), the
    # credential also on its own as the designation.
    provider, designation = printed, split_name_designation(printed)[1]
    if not split_name_designation(printed)[0]:
        return None
    dated: list[tuple[float, str]] = []
    for word in near:
        if word.box.cy < signature.top - 0.5 * line_h:
            continue
        for match in find_dates(word.content):
            if _plausible(match.group(1)):
                dated.append((_gap(signature, word.box), normalize_date(match.group(1))))
    row = ESigHit(
        key=KEY,
        region="",
        sentence=" ".join(word.content for word in near),
        scale="",
        ner_text=provider,
        provider_name=provider,
        designation=designation,
        signature_date=min(dated)[1] if dated else "",
        score=0.0,
        accepted=True,
        source=SOURCE,
    )
    row.value_at = at
    row.relation = rank[0]
    return row


# signer() result for a signature line labelled for someone other than the provider.
SOMEONE_ELSE = object()


def signer(
    signature: Box,
    words: list[Word],
    page_w: float,
    page_h: float,
    image=None,
    scale: tuple[float, float] = (1.0, 1.0),
    patients: set[str] | None = None,
) -> ESigHit | None | object:
    """The provider printed around one handwritten signature: from the page OCR, else from a
    second reading of the area around it (when the page image is given). A name the page OCR
    has only above the signature is checked against that second reading first: the signer's
    name is usually printed below the signature, and the page OCR often misses it.
    SOMEONE_ELSE when the line is labelled for a patient, guardian, witness or attorney."""
    line_h = median_height(words)
    area = _reach(signature, line_h, page_w, page_h)
    near = _inside(area, words)
    if near and _someone_else(signature, near, line_h):
        return SOMEONE_ELSE
    row = _signer_in(signature, near, line_h, patients or set()) if near else None
    if image is None:
        return row
    # Always read the area again: the page OCR often drops the line's label with the ink
    # ('Patient Signature/Power of Attorney' under a patient's signature).
    again = reread(image, area, scale)
    if again and _someone_else(signature, again, median_height(again)):
        return SOMEONE_ELSE
    if not again or (row is not None and row.relation < 2):
        return row
    second = _signer_in(signature, again, median_height(again), patients or set())
    if second is None and row is None:
        # Last look: the line right under the signature at full resolution (a stamp that
        # overlaps the start of the name: 'Signed [stamp] Rajinder Grover on 2/7/2025').
        width = signature.width()
        strip = Box(
            max(0.0, signature.left - 0.3 * width),
            signature.cy,
            min(page_w, signature.right + 2.5 * width) if page_w else signature.right + 2.5 * width,
            min(page_h, signature.bottom + 2.5 * line_h) if page_h else signature.bottom + 2.5 * line_h,
        )
        close = reread(image, strip, scale, side=_STRIP_SIDE)
        if close:
            second = _signer_in(signature, close, median_height(close), patients or set())
    if second is None or (row is not None and second.relation >= row.relation):
        return row
    second.source = f"{SOURCE}_reread"
    return second


def add_handwritten(record_id: str, result) -> None:
    """Add a row per signed handwritten signature to the page's e-signature rows (pipeline step,
    after the key-value fields; it reads the page image). Selected only when no printed
    e-signature on the page names a signer."""
    if not available() or not result.words:
        return
    from ..heading.extract import page_image

    region = text_end(result.words, result.page_w, result.page_h)
    image = page_image(record_id, result.page) if region is not None else None
    if image is None:
        return
    scale = (result.page_w / image.width, result.page_h / image.height)
    rows = result.rows.setdefault("electronic_signature", [])
    known = {_canon(row.provider_name) for row in rows if row.accepted and row.provider_name}
    patients = {_canon(row.value) for row in result.rows.get("name", []) if row.accepted and row.value}
    text_box = union_boxes([word.box for word in result.words])
    added: list[ESigHit] = []
    found = [(score, box) for score, box in detect(image, region, scale)
             if len(_inside(box, result.words)) < _MAX_WORDS_INSIDE]  # many words inside: printed text
    readings = [(score, box, signer(box, result.words, result.page_w, result.page_h, image, scale, patients))
                for score, box in found]
    # A mark on the same line as a patient's / guardian's signature (their handwritten date) is theirs too.
    theirs = [box for _, box, row in readings if row is SOMEONE_ELSE]
    for score, box, row in readings:
        if row is None or row is SOMEONE_ELSE or any(_same_line(box, other) for other in theirs):
            continue
        if _same_person(row.provider_name, known):
            continue
        known.add(_canon(row.provider_name))
        band = edge_band(box, result.page_h, text_box)
        row.region = f"keyless_{band}" if band else "mid"
        row.score = score
        added.append(row)
    if added and not any(row.selected for row in rows):
        max(added, key=lambda row: (bool(row.designation), bool(row.signature_date), row.score)).selected = True
    rows.extend(added)


def fill_after_model(log):
    """After a trained version's pick: the version never selects a handwritten row itself (it has
    never seen one, so its score for one means nothing); a page where it picked no e-signature
    takes the signer the rules selected when that signer came from a reading the version was
    never trained on (a handwritten signature, the name beside a 'Signed' status: source
    printed_beside, or the provider above an agent's signature line: AGENT_SOURCE), so its low
    score for it means nothing either. Other pages keep the version's pick."""
    if "model_selected" not in log.columns:
        return log
    esig = log[(log["field"] == "electronic_signature") & (log["model_selected"].astype(str) != "")]
    if esig.empty:
        return log
    yes = {"1", "True", "true", "1.0"}
    source = esig["rule_source"].astype(str).str.startswith(SOURCE)
    log.loc[esig.index[source], "model_selected"] = "0"
    picked = esig["model_selected"].astype(str).isin(yes) & ~source
    unseen = source | esig["rule_source"].astype(str).isin({"printed_beside", AGENT_SOURCE})
    handwritten = unseen & esig["rule_selected"].astype(str).isin(yes)
    for _, page in esig.groupby(["record_id", "file_name", "page_number"], sort=False):
        if picked[page.index].any():
            continue
        fill = page.index[handwritten[page.index]]
        if len(fill):
            log.loc[fill[:1], "model_selected"] = "1"
            log.loc[fill[:1], "model_accepted"] = "1"
    return log
