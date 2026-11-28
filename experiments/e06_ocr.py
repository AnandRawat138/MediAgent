"""Text-acquisition stage on real report text.

Real test-split reports are rendered three ways (digital PDF, clean scan, degraded scan) and sent
through the pipeline's own extract_text. The renderings are made here because the public collection
holds report text, not scanned paper; the paper states this. Character error rate is measured against
the source text, and the same LLM configuration then classifies each version, so any change in
prediction can be attributed to the acquisition stage.
"""
import io
import json
import random
import sys
from pathlib import Path

import fitz
import numpy as np
import pandas as pd
from PIL import Image, ImageFilter
from rapidfuzz.distance import Levenshtein

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from mediagent.modules.reports.pipeline import LLMConfig, ReportAnalyzer, extract_text, preprocess, validate_upload  # noqa: E402

N = 60
OUT = ROOT / "results" / "clinical"
df = pd.read_csv(ROOT / "data/processed/test.csv", dtype={"uid": str}).fillna("").sample(N, random_state=7)
examples = json.loads((ROOT / "data/processed/few_shot.json").read_text())
model = sys.argv[1] if len(sys.argv) > 1 else "qwen2.5:14b"
analyzer = ReportAnalyzer(LLMConfig(name="ocr", model=model), examples)
rng = random.Random(7)
np_rng = np.random.default_rng(7)


def digital_pdf(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_textbox(fitz.Rect(50, 50, 545, 790), text, fontsize=10, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


def page_image(pdf: bytes, dpi: int) -> Image.Image:
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        pix = doc[0].get_pixmap(dpi=dpi)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def to_scan_pdf(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    doc = fitz.open()
    page = doc.new_page(width=img.width * 72 / 200, height=img.height * 72 / 200)
    page.insert_image(page.rect, stream=buf.getvalue())
    data = doc.tobytes()
    doc.close()
    return data


def degrade(img: Image.Image) -> Image.Image:
    g = img.convert("L").rotate(rng.uniform(-1.5, 1.5), expand=True, fillcolor=255).filter(ImageFilter.GaussianBlur(0.8))
    a = np.asarray(g, dtype=np.float32) + np_rng.normal(0, 14, (g.height, g.width))
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).convert("RGB")


def norm(t: str) -> str:
    return " ".join(t.split())


def cer(ref: str, hyp: str) -> float:
    return Levenshtein.distance(norm(ref), norm(hyp)) / max(len(norm(ref)), 1)


results = []
path = OUT / "ocr_runs.jsonl"
done = {json.loads(line)["uid"] for line in path.open(encoding="utf8")} if path.exists() else set()
with path.open("a", encoding="utf8") as fh:
    for row in df.itertuples():
        if row.uid in done:
            continue
        pdf = digital_pdf(row.text)
        versions = {"digital": pdf, "scan": to_scan_pdf(page_image(pdf, 200)), "degraded": to_scan_pdf(degrade(page_image(pdf, 200)))}
        rec = {"uid": row.uid, "label": int(row.label)}
        for name, data in versions.items():
            text, method = extract_text(data, validate_upload("r.pdf", data))
            clean = preprocess(text)
            res = analyzer.analyze(clean)
            rec[name] = {"method": method, "cer": cer(row.text, clean), "pred": res.risk_ordinal, "status": res.status}
        fh.write(json.dumps(rec) + "\n")
        fh.flush()
print("done")
