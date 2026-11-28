"""Structured clinical-document pipeline.

ingest -> validate -> PDF text extraction -> OCR fallback -> preprocess ->
LLM orchestration -> schema validation -> ordinal risk assignment.
Persistence, events and human review are handled by the reports module.
This module holds no hospital state and cannot change any.
"""
from __future__ import annotations

import io
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path

import fitz  # PyMuPDF, renders scanned PDF pages for OCR
import pytesseract
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from PIL import Image
from pydantic import BaseModel, Field, ValidationError
from pypdf import PdfReader

pytesseract.pytesseract.tesseract_cmd = os.environ.get(
    "TESSERACT_CMD", r"C:\Program Files\Tesseract-OCR\tesseract.exe")

ALLOWED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MIN_PDF_CHARS = 40  # below this a PDF is treated as scanned


class RiskCategory(str, Enum):
    routine = "routine"
    low = "low"
    moderate = "moderate"
    high = "high"


# The model produces text categories; evaluation normalises them to R0-R3.
RISK_TO_ORDINAL = {RiskCategory.routine: 0, RiskCategory.low: 1,
                   RiskCategory.moderate: 2, RiskCategory.high: 3}


class ReportAnalysis(BaseModel):
    findings: list[str] = Field(description="Findings stated in the report, verbatim or closely paraphrased")
    summary: str = Field(min_length=1, description="One or two sentence summary of the report")
    risk_category: RiskCategory


class DocumentError(ValueError):
    pass


def validate_upload(filename: str, data: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise DocumentError(f"unsupported file type: {suffix or 'none'}")
    if not data:
        raise DocumentError("empty file")
    if len(data) > MAX_UPLOAD_BYTES:
        raise DocumentError("file too large")
    magic_ok = (data[:4] == b"%PDF") if suffix == ".pdf" else (
        data[:8] == b"\x89PNG\r\n\x1a\n" if suffix == ".png" else data[:3] == b"\xff\xd8\xff")
    if not magic_ok:
        raise DocumentError("file content does not match its extension")
    return suffix


def ocr_image(image: Image.Image) -> str:
    return pytesseract.image_to_string(image, lang="eng")


def extract_text(data: bytes, suffix: str) -> tuple[str, str]:
    """Return (text, method). Direct extraction is preferred; OCR is the fallback."""
    if suffix != ".pdf":
        return ocr_image(Image.open(io.BytesIO(data))), "ocr"
    text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages)
    if len(text.strip()) >= MIN_PDF_CHARS:
        return text, "pdf"
    pages = []
    with fitz.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            pix = page.get_pixmap(dpi=200)
            pages.append(ocr_image(Image.frombytes("RGB", (pix.width, pix.height), pix.samples)))
    return "\n".join(pages), "ocr"


def preprocess(text: str) -> str:
    text = text.replace("\x0c", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


RUBRIC_RADIOLOGY = """You assist qualified clinicians by structuring chest radiology reports. You do not diagnose.
Assign exactly one risk category from what the report states:
- routine: normal study, no finding of concern.
- low: only chronic, incidental, degenerative, healed or device-related findings (for example old granuloma, spondylosis, scoliosis, tortuous aorta, mild atelectasis, mild or borderline cardiomegaly, stable hardware).
- moderate: findings that usually warrant clinical follow-up (for example opacity, nodule, small pleural effusion, infiltrate, pulmonary congestion, interstitial disease, rib fracture, moderate or severe atelectasis or cardiomegaly).
- high: potentially acute or serious findings needing urgent review (for example pneumothorax, pneumonia, consolidation, pulmonary edema, mass, large pleural effusion, aortic aneurysm, heart failure, mediastinal shift, cavitation).
If findings fall in several categories, choose the highest. Base the answer only on the report text. XXXX marks a de-identified word."""

RUBRIC_TRIAGE = """You assist qualified clinicians by structuring emergency department triage records. You do not diagnose or decide care.
Assign exactly one risk category from what the record states, as a triage nurse would judge urgency on arrival:
- routine: non-urgent. Minor or chronic complaint with normal vital signs and no significant pain; care could safely wait.
- low: less urgent. Stable, with a complaint likely needing simple assessment; mild to moderate pain; normal or near-normal vital signs.
- moderate: urgent. A complaint that may progress to a serious problem, moderate to severe pain, or vital signs mildly outside the normal range; the patient is stable for now.
- high: emergent or immediately life-threatening. Severe breathing, circulatory or neurological compromise, altered consciousness, markedly abnormal vital signs, or a complaint such as chest pain or stroke symptoms needing rapid intervention.
Weigh the chief complaint, mental status, pain score and vital signs together. Base the answer only on the record."""
RUBRICS = {"radiology": RUBRIC_RADIOLOGY, "triage": RUBRIC_TRIAGE}

SCHEMA_INSTRUCTION = """Return only a JSON object with keys: "findings" (array of strings), "summary" (string), "risk_category" (one of routine, low, moderate, high)."""
FREEFORM_INSTRUCTION = """Write a short assessment in plain sentences, and finish with the line: Risk category: <routine|low|moderate|high>"""


@dataclass(frozen=True)
class LLMConfig:
    name: str
    model: str = "qwen2.5:14b"
    rubric: str = "radiology"
    few_shot: bool = True
    schema: bool = True  # schema-constrained JSON with validation and one retry
    temperature: float = 0.0
    seed: int = 42
    num_predict: int = 400
    num_ctx: int = 8192
    base_url: str = field(default_factory=lambda: os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"))


@dataclass
class AnalysisResult:
    status: str  # "ok" or "failed"
    analysis: dict | None = None
    risk_ordinal: int = -1
    attempts: int = 0
    latency_s: float = 0.0
    error: str | None = None
    raw: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _few_shot_block(examples: list[dict]) -> str:
    lines = []
    for ex in examples:
        lines.append(f"REPORT:\n{ex['text']}\nCORRECT RISK CATEGORY: {ex['category']}\n")
    return "Worked examples:\n\n" + "\n".join(lines)


class ReportAnalyzer:
    def __init__(self, config: LLMConfig, examples: list[dict] | None = None):
        self.config = config
        self.examples = examples or []
        kwargs = dict(model=config.model, temperature=config.temperature, seed=config.seed,
                      num_predict=config.num_predict, num_ctx=config.num_ctx, base_url=config.base_url, keep_alive="60m")
        if config.schema:
            kwargs["format"] = ReportAnalysis.model_json_schema()
        self.llm = ChatOllama(**kwargs)

    def _messages(self, text: str) -> list:
        system = RUBRICS[self.config.rubric] + "\n\n" + (SCHEMA_INSTRUCTION if self.config.schema else FREEFORM_INSTRUCTION)
        if self.config.few_shot and self.examples:
            system += "\n\n" + _few_shot_block(self.examples)
        return [SystemMessage(content=system), HumanMessage(content=f"REPORT:\n{text}")]

    def analyze(self, text: str) -> AnalysisResult:
        start = time.perf_counter()
        result = AnalysisResult(status="failed")
        for attempt in range(1, 3 if self.config.schema else 2):
            result.attempts = attempt
            try:
                raw = self.llm.invoke(self._messages(text)).content
            except Exception as exc:  # model or transport failure must surface, not pass as output
                result.error = f"llm_error: {exc}"
                continue
            result.raw = raw
            parsed = self._parse(raw)
            if parsed is None:
                result.error = "invalid_output"
                continue
            result.status, result.error = "ok", None
            result.analysis = parsed.model_dump(mode="json")
            result.risk_ordinal = RISK_TO_ORDINAL[parsed.risk_category]
            break
        result.latency_s = time.perf_counter() - start
        return result

    def _parse(self, raw: str) -> ReportAnalysis | None:
        if self.config.schema:
            try:
                return ReportAnalysis.model_validate(json.loads(raw))
            except (ValidationError, json.JSONDecodeError):
                return None
        match = re.findall(r"risk category\W*(routine|low|moderate|high)", raw, re.I)
        if not match:
            return None
        return ReportAnalysis(findings=[], summary=raw[:500], risk_category=match[-1].lower())


def analyze_document(filename: str, data: bytes, analyzer: ReportAnalyzer) -> tuple[AnalysisResult, str, str]:
    suffix = validate_upload(filename, data)
    text, method = extract_text(data, suffix)
    clean = preprocess(text)
    if len(clean) < MIN_PDF_CHARS:
        return AnalysisResult(status="failed", error="no_extractable_text"), clean, method
    return analyzer.analyze(clean), clean, method
