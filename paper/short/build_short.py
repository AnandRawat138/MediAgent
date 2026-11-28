"""Build the condensed journal versions (CMPB and Health and Technology).

For each version: inline the result macros and the shared body into one .tex file, keep only the
bibliography entries it cites, copy the figures, compile with pdflatex + bibtex, and report the word
count of the main text (excluding abstract, tables, figure captions and references, as both journals
count it), the number of references, and any LaTeX errors, undefined references or overfull boxes."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
PAPER = HERE.parent
EARLY_FLOATS = [("fig:lockconfirm", "\\subsection{Clinical document pipeline}"),
                ("fig:clinical", "\\subsection{Data}"),
                ("fig:confusion", "\\subsection{Experiments and statistics}"),
                ("fig:conflicts", "\\section{Results}")]
VERSIONS = {"cmpb": ("cmpb.tex", "submission_cmpb", 3500, 50), "ht": ("ht.tex", "submission_ht", 3500, None)}


def strip_comments(t):
    return re.sub(r"(?<!\\)%.*", "", t)


def body_words(body):
    t = strip_comments(body)
    t = re.sub(r"\\begin\{(widefigure|widetable|coltable)\}.*?\\end\{\1\}", " ", t, flags=re.S)
    t = re.sub(r"\\begin\{equation\}.*?\\end\{equation\}", " ", t, flags=re.S)
    t = re.sub(r"\\(cite|ref|label)\{[^}]*\}", " ", t)
    t = re.sub(r"\\(section|subsection)\*?\{([^}]*)\}", r" \2 ", t)
    t = re.sub(r"\\[A-Za-z]+\*?", " x ", t)  # each macro (mostly a number) counts as one word
    t = re.sub(r"[{}$~\\]", " ", t)
    return len([w for w in t.split() if re.search(r"[A-Za-z0-9]", w)])


def build(name):
    src, outdir, word_limit, ref_limit = VERSIONS[name]
    out = PAPER / outdir
    out.mkdir(exist_ok=True)
    for f in out.iterdir():  # clear contents (the folder itself may be open elsewhere)
        shutil.rmtree(f) if f.is_dir() else f.unlink()
    tex = (HERE / src).read_text(encoding="utf8")
    body = (HERE / "body.tex").read_text(encoding="utf8")
    macros = (PAPER / "results_macros.tex").read_text(encoding="utf8")
    tex = tex.replace("\\input{results_macros}", "% ---- result macros generated from results/ (experiments/e13_macros.py)\n" + macros)
    if name == "cmpb":
        # Two-column layout: a full-width figure can only appear at the top of a later page, so define the
        # results figures earlier in the source to keep each within a page of its first citation.
        for label, anchor in EARLY_FLOATS:
            block = re.search(r"\\begin\{widefigure\}(?:(?!\\end\{widefigure\}).)*?\\label\{" + label + r"\}.*?\\end\{widefigure\}\n*", body, re.S)
            assert block and anchor in body, label
            body = body.replace(block.group(0), "")
            body = body.replace(anchor, block.group(0) + anchor, 1)
    tex = tex.replace("\\input{body}", "% ---- main text\n" + body)
    tex = tex.replace("\\input{abstract_parts}", (PAPER / "abstract_parts.tex").read_text(encoding="utf8"))
    for tikz in re.findall(r"\\input\{(figures/tikz_\w+)\}", tex):
        tex = tex.replace(f"\\input{{{tikz}}}", (PAPER / f"{tikz}.tex").read_text(encoding="utf8"))
    main = out / f"{name}_manuscript.tex"
    main.write_text(tex, encoding="utf8")

    cited = []
    for g in re.findall(r"\\cite\{([^}]*)\}", strip_comments(tex)):
        cited += [c.strip() for c in g.split(",")]
    cited = list(dict.fromkeys(cited))
    bib = (PAPER / "references_all.bib").read_text(encoding="utf8")
    entries = {k: "@" + t + "{" + k + "," + b + "\n}" for t, k, b in re.findall(r"@(\w+)\{([^,]+),(.*?)\n\}", bib, re.S)}
    missing = [c for c in cited if c not in entries]
    (out / "references.bib").write_text("\n\n".join(entries[c] for c in cited if c in entries) + "\n", encoding="utf8")
    (out / "figures").mkdir()
    for f in re.findall(r"\\includegraphics(?:\[[^]]*\])?\{([^}]+)\}", tex):
        shutil.copy(PAPER / (f + ".pdf"), out / (f + ".pdf"))
    if name == "cmpb":  # CMPB wants highlights as a separate file: 3-5 bullets, <= 85 characters each
        hl = (HERE / "highlights.txt").read_text(encoding="utf8")
        bullets = [l[2:] for l in hl.splitlines() if l.startswith("- ")]
        assert 3 <= len(bullets) <= 5 and all(len(b) <= 85 for b in bullets), [len(b) for b in bullets]
        shutil.copy(HERE / "highlights.txt", out / "highlights.txt")
    if name == "ht":
        for f in ("sn-jnl.cls", "sn-basic.bst"):
            shutil.copy(PAPER / f, out / f)

    stem = main.stem
    run = lambda *cmd: subprocess.run(cmd, cwd=out, capture_output=True, text=True, errors="replace")
    run("pdflatex", "-interaction=nonstopmode", main.name)
    run("bibtex", stem)
    run("pdflatex", "-interaction=nonstopmode", main.name)
    run("pdflatex", "-interaction=nonstopmode", main.name)
    log = (out / f"{stem}.log").read_text(encoding="latin-1")
    errors = sorted(set(re.findall(r"^! (.*)$", log, re.M)))
    undefined = len(re.findall(r"(Citation|Reference) .* undefined", log))
    overfull = re.findall(r"Overfull \\hbox \(([\d.]+)pt", log)
    pages = re.search(r"Output written on .*?\((\d+) pages", log)
    words = body_words(body)
    pending = len(re.findall(r"\\newcommand\{\\\w+\}\{\{\\color\{red\}\?\?\}\}", macros))
    print(f"[{name}] pages {pages.group(1) if pages else '?'} | main-text words {words} (limit {word_limit}) | "
          f"references {len(cited)} (limit {ref_limit}) missing {missing} | errors {errors} | undefined {undefined} | "
          f"overfull {overfull} | pending result macros {pending}")
    for f in out.glob(f"{stem}.*"):
        if f.suffix in (".aux", ".blg", ".out", ".log"):
            f.unlink()


for n in (sys.argv[1:] or VERSIONS):
    build(n)
