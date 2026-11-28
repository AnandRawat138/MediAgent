"""Frozen rule mapping human-assigned MeSH indexing to study-defined R0-R3.

The rule looks only at the indexers' MeSH tags, never at report text or model
output. It was fixed before any classifier was trained or run. It is NOT a
clinical triage instrument and has not been reviewed by a clinician.

R0  routine / no immediate concern : indexers tagged the report "normal"
R1  low risk                       : chronic, incidental, degenerative or device findings
R2  moderate, review recommended   : findings that usually warrant clinical follow-up
R3  high, urgent review            : potentially acute or serious findings
The highest tier reached by any tag wins. Unknown tags fall to R1.
"""
from __future__ import annotations

R3_TERMS = {
    "pneumothorax", "hydropneumothorax", "pneumoperitoneum", "pulmonary edema",
    "pneumonia", "consolidation", "aortic aneurysm", "mass", "heart failure",
    "pericardial effusion", "cavitation", "tuberculosis", "subcutaneous emphysema",
    "dislocations", "shift",
}
R2_TERMS = {
    "pleural effusion", "opacity", "airspace disease", "infiltrate",
    "pulmonary congestion", "nodule", "fractures, bone", "density",
    "lung diseases, interstitial", "bronchiectasis", "cysts", "foreign bodies",
    "lymph nodes", "volume loss", "pulmonary fibrosis", "fibrosis",
    "hypertension, pulmonary", "cystic fibrosis", "sarcoidosis", "bronchitis",
    "hernia, diaphragmatic", "expansile bone lesions", "blister", "lucency",
}
# Findings whose tier rises only when the indexers recorded a severity modifier.
SEVERITY_ESCALATE_R3 = {"pleural effusion", "airspace disease", "opacity"}
SEVERITY_ESCALATE_R2 = {"pulmonary atelectasis", "cardiomegaly", "emphysema",
                        "pulmonary emphysema", "pulmonary disease, chronic obstructive"}
SEVERE_MODIFIERS = {"moderate", "severe", "large"}
NON_FINDING_TAGS = {"no indexing", "technical quality of image unsatisfactory"}


def tag_tier(tag: str) -> int:
    parts = [p.strip().lower() for p in tag.split("/")]
    head, mods = parts[0], set(parts[1:])
    severe = bool(mods & SEVERE_MODIFIERS)
    if head in R3_TERMS or (head in SEVERITY_ESCALATE_R3 and severe):
        return 3
    if head in R2_TERMS or (head in SEVERITY_ESCALATE_R2 and severe):
        return 2
    return 1


def mesh_to_risk(mesh: str) -> int | None:
    """Return 0-3, or None when the indexers gave no usable finding."""
    tags = [t.strip() for t in mesh.split(";") if t.strip()]
    if not tags:
        return None
    if all(t.lower() == "normal" for t in tags):
        return 0
    findings = [t for t in tags if t.split("/")[0].strip().lower() not in NON_FINDING_TAGS
                and t.lower() != "normal"]
    if not findings:
        return None
    return max(tag_tier(t) for t in findings)
