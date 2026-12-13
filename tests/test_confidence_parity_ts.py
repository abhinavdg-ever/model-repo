"""2026-12-13 (user: "Ensure the history and the analysis show same numbers"): the History list's
confidence (backend chart_confidence.py) and the Accuracy / Confidence Analysis one (frontend
confidenceLevel.ts) score the same random pages and charts identically. Runs the real TypeScript
through esbuild and node; skipped where they are not installed."""
import json
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "review-ui" / "frontend"
ESBUILD = FRONTEND / "node_modules" / ".bin" / "esbuild"
sys.path.insert(0, str(ROOT / "review-ui" / "backend"))

pytestmark = pytest.mark.skipif(not (shutil.which("node") and ESBUILD.exists()), reason="node / esbuild not installed")


def _pages(n=1500):
    rnd = random.Random(7)

    def c():
        return rnd.choice([None, round(rnd.random(), 4), 0.995, 0.95, 0.8, 0.6, 0.5, 0.4, 0.3])

    out = []
    for _ in range(n):
        has = rnd.random() < 0.85
        keys = ("member_name", "member_dob", "dos", "page_type", "codability", "provider", "orientation", "blank_junk")
        conf = {k: v for k in keys if (v := c()) is not None} if has else {}
        out.append({"hasFinal": has, "finalConfidences": conf,
                    "finalMemberName": rnd.choice(["Jane Doe", "Not Found", None]),
                    "finalMemberDob": rnd.choice(["1950-01-01", "Not Found", None]),
                    "memberName": rnd.choice(["Jane Doe", None]), "memberDob": rnd.choice(["1950-01-01", None]),
                    "finalDosFrom": rnd.choice(["2024-01-02", "Not Found", None]), "dosFrom": rnd.choice(["2024-01-02", None]),
                    "finalPageType": rnd.choice(["Progress Note", "Discharge Summary", "Invoice", "Lab Report", None]),
                    "pageType": rnd.choice(["Progress Note", "Junk", None]),
                    "blankOrJunk": rnd.choice(["No", "Yes (Junk)", "Yes (Blank)", None]), "isDuplicate": rnd.random() < 0.05,
                    "dosConfidence": c(), "pageTypeConfidence": c(), "blankJunkConfidence": c(),
                    "measuredConfidences": {"orientation": c()}, "reviewFields": []})
    return out


def test_history_and_analysis_score_alike(tmp_path):
    from app.services.chart_confidence import chart_level, view_page_level

    pages = _pages()
    (tmp_path / "pages.json").write_text(json.dumps(pages), encoding="utf-8")
    entry = tmp_path / "entry.ts"
    entry.write_text(
        f'import {{ chartConfidence, pageConfidence }} from {json.dumps(str(FRONTEND / "src" / "confidenceLevel"))};\n'
        'const pages = JSON.parse(require("fs").readFileSync(process.argv[2], "utf8"));\n'
        "const one = pages.map((p: any) => { const pc = pageConfidence(p); return pc.level ? [pc.level, pc.value] : null; });\n"
        "const charts = [];\n"
        "for (let i = 0; i < pages.length; i += 25) { const c = chartConfidence(pages.slice(i, i + 25)); charts.push([c.level, c.value]); }\n"
        "console.log(JSON.stringify({ one, charts }));\n", encoding="utf-8")
    bundle = tmp_path / "bundle.js"
    subprocess.run([str(ESBUILD), str(entry), "--bundle", "--platform=node", f"--outfile={bundle}", "--log-level=error"],
                   check=True, cwd=FRONTEND)
    ts = json.loads(subprocess.run(["node", str(bundle), str(tmp_path / "pages.json")], check=True,
                                   capture_output=True, text=True).stdout)
    py = [view_page_level(p) for p in pages]
    for got, want in zip(ts["one"], py):
        assert (got is None) == (want is None)
        if got:
            assert got[0] == want[0] and abs(got[1] - want[1]) < 1e-4
    for k, got in enumerate(ts["charts"]):
        want = chart_level(py[25 * k:25 * k + 25])
        assert got[0] == want["level"] and abs((got[1] or 0) - (want["value"] or 0)) < 1e-4
