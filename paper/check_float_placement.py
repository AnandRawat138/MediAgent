"""Report, for each figure and table of each built PDF, the page of its first citation in the text and
the page where it is printed. A float printed more than one page after its first citation has drifted."""
import re
import sys
from pathlib import Path

import fitz

HERE = Path(__file__).parent
PDFS = {"jms": "submission/mediagent_jms.pdf", "cmpb": "submission_cmpb/cmpb_manuscript.pdf",
        "ht": "submission_ht/ht_manuscript.pdf", "ijhtm": "submission_ijhtm/ijhtm_manuscript.pdf"}
CAPTION = re.compile(r"^(Fig\.|Figure|Table)\s+(\d+)\b", re.M)
CITE = re.compile(r"\b(Fig\.|Figs\.|Figure|Figures|Table|Tables)\s*~?\s*(\d+)")

bad_total = 0
for name, rel in PDFS.items():
    if len(sys.argv) > 1 and name not in sys.argv[1:]:
        continue
    doc = fitz.open(HERE / rel)
    printed, cited = {}, {}
    for pno, page in enumerate(doc, 1):
        for block in page.get_text("blocks"):
            text = block[4].strip()
            m = CAPTION.match(text)
            kind_of = lambda k: "Table" if k == "Table" else "Figure"  # noqa: E731
            if m and len(text) > 25:  # a caption, not a bare reference
                printed.setdefault((kind_of(m.group(1)), int(m.group(2))), pno)
                text = text[m.end():]
            for c in CITE.finditer(text):
                key = ("Table" if c.group(1).startswith("Table") else "Figure", int(c.group(2)))
                cited.setdefault(key, pno)
    rows = []
    for key in sorted(printed):
        c = cited.get(key)
        drift = printed[key] - c if c else None
        flag = "" if drift is None or -1 <= drift <= 1 else "  <-- drifted"
        bad_total += bool(flag)
        rows.append(f"  {key[0]} {key[1]:>2}: cited p.{c}  printed p.{printed[key]}{flag}")
    print(f"[{name}] {len(doc)} pages")
    print("\n".join(rows))
print("drifted floats:", bad_total)
