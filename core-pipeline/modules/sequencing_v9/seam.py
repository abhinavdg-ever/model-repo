"""The seam text model: P(page b's opening continues page a's ending).

A small cross-encoder (MiniLM): input "[CLS] a's last lines [SEP] b's first lines", one output.
Read from a local folder (config.json, tokenizer, weights, seam_meta.json); CPU only; nothing is
downloaded. Needs torch and transformers.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

import numpy as np

META = "seam_meta.json"


class SeamScorer:
    def __init__(self, path: Path, batch: int = 64):
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(str(path), local_files_only=True)
        self.model = AutoModelForSequenceClassification.from_pretrained(str(path), local_files_only=True).eval()
        meta = Path(path) / META
        found = json.loads(meta.read_text(encoding="utf-8")) if meta.is_file() else {}
        self.max_length = int(found.get("max_length") or 256)  # the length it was trained with
        self.batch = batch

    def score(self, left: Sequence[str], right: Sequence[str]) -> np.ndarray:
        out = []
        with self.torch.no_grad():
            for i in range(0, len(left), self.batch):
                enc = self.tokenizer(list(left[i:i + self.batch]), list(right[i:i + self.batch]), truncation=True,
                                     max_length=self.max_length, padding=True, return_tensors="pt")
                logits = self.model(**enc).logits.reshape(-1)
                out.append(self.torch.sigmoid(logits).numpy())
        return np.concatenate(out) if out else np.zeros(0)


def seam_for_pairs(scorer: SeamScorer, cf, pairs: Sequence[tuple[int, int]]) -> dict[tuple[int, int], float]:
    """{(a, b): probability} for the pairs of two real pages (``cf``: features.ChartFeatures)."""
    texts = {p.page_number: (p.tail_text or "", p.head_text or "") for p in cf.pages}
    real = [(a, b) for a, b in pairs if a in texts and b in texts]
    probs = scorer.score([texts[a][0] for a, _ in real], [texts[b][1] for _, b in real])
    return {pair: float(p) for pair, p in zip(real, probs)}
