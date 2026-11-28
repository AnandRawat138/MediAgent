"""List every number typed directly into the manuscript body (outside macros, TikZ and comments),
so each can be checked against its source. Run before submission."""
import re
from pathlib import Path

t = (Path(__file__).parent / "mediagent_jms.tex").read_text(encoding="utf8")
a = t.index(r"\begin{document}")
b = t.index(r"\backmatter")
body = re.sub(r"(?<!\\)%.*", "", t[a:b])
body = re.sub(r"\\begin\{tikzpicture\}.*?\\end\{tikzpicture\}", "", body, flags=re.S)
body = re.sub(r"\\(cite|ref|label|includegraphics|eqref)\{[^}]*\}", "", body)
body = re.sub(r"\{[\d.]+\\textwidth\}", "", body)
for m in re.finditer(r"(?<![\\\w.{])(\d[\d,.]*)", body):
    ctx = body[max(0, m.start() - 60):m.end() + 25].replace("\n", " ")
    print(f"{m.group(1):>10} | {ctx}")
