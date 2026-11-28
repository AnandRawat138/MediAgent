"""Make the single-file submission the journal asks for: inline the generated result macros
and keep only the bibliography entries the manuscript cites. Also checks references and labels."""
import collections
import re
import shutil
from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "submission"
OUT.mkdir(exist_ok=True)
tex = (HERE / "mediagent_jms.tex").read_text(encoding="utf8")
macros = (HERE / "results_macros.tex").read_text(encoding="utf8")
body = re.sub(r"(?<!\\)%.*", "", tex)

defined = set(re.findall(r"\\newcommand\{\\(\w+)\}", macros))
used = set(re.findall(r"(?<!\\)\\([A-Z][A-Za-z]+)\b", body)) - {"TeX", "LaTeX"}
missing = sorted(m for m in used if m not in defined and not re.search(r"\\newcommand\{\\" + m, body))
unused = sorted(defined - used)

cites = []
for group in re.findall(r"\\cite\{([^}]*)\}", body):
    cites += [c.strip() for c in group.split(",")]
cited = list(dict.fromkeys(cites))
bib = (HERE / "references_all.bib").read_text(encoding="utf8")
entries = {k: "@" + t + "{" + k + "," + b + "\n}" for t, k, b in re.findall(r"@(\w+)\{([^,]+),(.*?)\n\}", bib, re.S)}
missing_bib = [c for c in cited if c not in entries]
(OUT / "references.bib").write_text("\n\n".join(entries[c] for c in cited if c in entries) + "\n", encoding="utf8")

labels = re.findall(r"\\label\{([^}]+)\}", body)
refs = set(re.findall(r"\\(?:eq)?ref\{([^}]+)\}", body))
dup = [k for k, v in collections.Counter(labels).items() if v > 1]
undefined_refs = sorted(refs - set(labels))
placeholders = re.findall(r"^%(ABSTRACT|CLINICAL_\w+|CONCLUSION)\s*$", tex, re.M)

final = tex.replace("\\input{results_macros}", "% ---- result macros generated from results/ (experiments/e13_macros.py)\n" + macros)
final = final.replace("\\input{abstract_parts}", (HERE / "abstract_parts.tex").read_text(encoding="utf8"))
(OUT / "mediagent_jms.tex").write_text(final, encoding="utf8")
for f in ("sn-jnl.cls", "sn-basic.bst"):
    shutil.copy(HERE / f, OUT / f)
shutil.copytree(HERE / "figures", OUT / "figures", dirs_exist_ok=True)

print(f"cited {len(cited)} | bib missing {missing_bib} | macros used {len(used & defined)} missing {missing} | unused macros {len(unused)}")
print(f"labels {len(labels)} duplicate {dup} undefined refs {undefined_refs} | braces {body.count('{') - body.count('}')} | placeholders left {placeholders}")
for env in ("figure", "table", "equation", "itemize", "tikzpicture", "tabular*"):
    a, b = body.count("\\begin{" + env + "}"), body.count("\\end{" + env + "}")
    if a != b:
        print("UNBALANCED", env, a, b)
