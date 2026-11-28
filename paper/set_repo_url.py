"""Set the public repository address in every manuscript version (\\RepoURL in the JMS, CMPB and
Health and Technology wrappers; ijhtm/repo_url.txt for the IJHTM title page)."""
import re
import sys
from pathlib import Path

HERE = Path(__file__).parent
url = sys.argv[1]
for f in ("mediagent_jms.tex", "short/cmpb.tex", "short/ht.tex"):
    p = HERE / f
    t = p.read_text(encoding="utf8")
    line = "\\newcommand{\\RepoURL}{" + url + "}"
    if "\\newcommand{\\RepoURL}" in t:
        t = re.sub(r"\\newcommand\{\\RepoURL\}\{[^}]*\}", lambda m: line, t)
    else:
        t = t.replace("\\begin{document}", line + "\n\n\\begin{document}", 1)
    if "{url}" not in t and "hyperref" not in t:
        t = t.replace("\\usepackage{graphicx}", "\\usepackage{graphicx}\n\\usepackage{url}", 1)
    p.write_text(t, encoding="utf8")
(HERE / "ijhtm" / "repo_url.txt").write_text(url + "\n", encoding="utf8")
print("repository address set to", url)
