"""Build the Inderscience (IJHTM) submission from the shared sources.

Produces, in paper/submission_ijhtm/:
  ijhtm_manuscript.pdf  anonymised manuscript for double-blind review (no names, no acknowledgements,
                        repository address withheld), Harvard name-date references, figures at the end
  ijhtm_title_page.pdf  authors, affiliations, corresponding author, biographical notes, acknowledgements
                        and repository address, for the online submission form

The main text is the full manuscript (mediagent_jms.tex, between \\maketitle and \\backmatter); every
reported number is a macro generated from results/ (experiments/e13_macros.py). The script checks the
journal's limits: abstract under 150 words, 10-15 keywords, 5,000-7,000 words of main text, and that no
author-identifying string appears in the anonymised manuscript."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
PAPER = HERE.parent
OUT = PAPER / "submission_ijhtm"
REPO_URL = (HERE / "repo_url.txt").read_text(encoding="utf8").strip() if (HERE / "repo_url.txt").exists() else ""
IDENTIFYING = ["Rawat", "Agarwal", "Anandi", "Brijesh", "PSIT", "Kanpur", "anandrawat", "github.com"]


# ------------------------------------------------------------------ bibliography (Harvard, Inderscience style)
def parse_bib(text):
    entries = {}
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", text):
        kind, key = m.group(1).lower(), m.group(2)
        i, depth = m.end(), 1
        while depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        body = text[m.end():i - 1]
        fields = {}
        for f in re.finditer(r"(\w+)\s*=\s*\{", body):
            j, d = f.end(), 1
            while d:
                d += {"{": 1, "}": -1}.get(body[j], 0)
                j += 1
            fields[f.group(1).lower()] = re.sub(r"\s+", " ", body[f.end():j - 1]).strip()
        entries[key] = (kind, fields)
    return entries


def split_top(s, sep=" and "):
    parts, depth, cur, i = [], 0, "", 0
    while i < len(s):
        if s.startswith(sep, i) and depth == 0:
            parts.append(cur.strip()); cur = ""; i += len(sep); continue
        depth += {"{": 1, "}": -1}.get(s[i], 0)
        cur += s[i]; i += 1
    parts.append(cur.strip())
    return parts


def plain(s):
    s = re.sub(r"\\[\"'`^~=.uvHckrb]\s*", "", s)
    return s.replace("{", "").replace("}", "")


def initials(first):
    out = []
    for tok in first.split():
        pieces = [p for p in tok.split("-") if plain(p)]
        out.append("-".join(plain(p)[0] for p in pieces) + ".")
    return "".join(out)


def person(name):
    if name.startswith("{") and name.endswith("}"):
        return name[1:-1], None  # organisation
    if "," in name:
        last, first = [x.strip() for x in name.split(",", 1)]
    else:
        bits = name.split()
        last, first = bits[-1], " ".join(bits[:-1])
    return last, initials(first)


PROPER = {"Korean", "Manchester", "Indiana", "Chubby", "ZooKeeper", "Tesseract", "Baymax", "English", "Internet",
          "Vicuna", "Gemini", "DeepSeek", "Qwen", "Llama", "Duke", "I", "II"}
KEEP_PHRASES = ["Korean Triage and Acuity Scale", "Manchester Triage System", "Emergency Severity Index",
                "Global Strategy on Digital Health", "World Health Organization", "Unified Medical Language System"]


def sentence_case(title):
    protected = {}

    def keep(m):
        k = f"@@{len(protected)}@@"
        protected[k] = m.group(1)
        return k
    t = re.sub(r"\{([^{}]*)\}", keep, title)
    for ph in KEEP_PHRASES:
        t = t.replace(ph, keep(re.match(r"(.*)", ph, re.S)))
    words = t.split(" ")
    out = []
    for i, w in enumerate(words):
        start = i == 0  # Inderscience style: only the first word is capitalised, also after a colon
        if not start:  # lower-case each Titlecase part (also inside hyphenated words); keep acronyms and names
            w = re.sub(r"(?<![A-Za-z])([A-Z][a-z]*)(?![A-Za-z])",
                       lambda p: p.group(1) if p.group(1) in PROPER or (len(p.group(1)) == 1 and p.group(1) != "A")
                       else p.group(1).lower(), w)
        out.append(w)
    t = " ".join(out)
    for k, v in protected.items():
        t = t.replace(k, v)
    return t


def fmt_entry(kind, f):
    people = [person(a) for a in split_top(f["author"])]
    others = any(p[0] == "others" for p in people)
    people = [p for p in people if p[0] != "others"]
    names = [last if ini is None else f"{last}, {ini}" for last, ini in people]
    if others:
        auth = ", ".join(names) + " et al."
    elif len(names) == 1:
        auth = names[0]
    else:
        auth = ", ".join(names[:-1]) + " and " + names[-1]
    year = f["year"]
    title = sentence_case(f["title"])
    doi = f", https://doi.org/{f['doi']}" if "doi" in f else ""
    pages = f.get("pages", "")
    pp = (f"pp.{pages}" if "--" in pages else f"p.{pages}") if pages else ""
    if kind == "article":
        parts = [f"\\textit{{{f['journal']}}}"]
        if "volume" in f:
            parts.append(f"Vol. {f['volume']}")
        if "number" in f:
            parts.append(f"No. {f['number']}")
        if pp:
            parts.append(pp)
        return f"{auth} ({year}) `{title}', " + ", ".join(parts) + doi + "."
    if kind == "inproceedings":
        parts = [f"\\textit{{{f['booktitle']}}}"]
        for k in ("publisher", "address"):
            if k in f:
                parts.append(f[k])
        if "volume" in f:
            parts.append(f"Vol. {f['volume']}")
        if pp:
            parts.append(pp)
        return f"{auth} ({year}) `{title}', " + ", ".join(parts) + doi + "."
    if kind == "book":
        return f"{auth} ({year}) \\textit{{{title}}}, {f['publisher']}, {f.get('address', '')}".rstrip(", ") + doi + "."
    return f"{auth} ({year}) \\textit{{{title}}}, {f.get('howpublished', '')}".rstrip(", ") + doi + "."


def short_label(f):
    people = [person(a) for a in split_top(f["author"])]
    others = any(p[0] == "others" for p in people)
    lasts = [p[0] for p in people if p[0] != "others"]
    if others or len(lasts) >= 3:
        return f"{lasts[0]} et~al."
    if len(lasts) == 2:
        return f"{lasts[0]} and {lasts[1]}"
    return lasts[0]


def bibliography(keys, entries):
    rows = []
    for k in keys:
        kind, f = entries[k]
        rows.append([plain(person(split_top(f["author"])[0])[0]).lower(), f["year"], k, short_label(f), fmt_entry(kind, f)])
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    seen = {}
    for r in rows:
        seen.setdefault((r[3], r[1]), []).append(r)
    for group in seen.values():
        if len(group) > 1:
            for letter, r in zip("abcdefgh", group):
                r[1] += letter
                r[4] = r[4].replace(f"({r[1][:-1]})", f"({r[1]})", 1)
    items = [f"\\bibitem[{{{r[3]}({r[1]})}}]{{{r[2]}}}\n{r[4]}\n" for r in rows]
    return "\\begin{thebibliography}{" + str(len(items)) + "}\n\\small\n" + "\n".join(items) + "\\end{thebibliography}\n"


# ------------------------------------------------------------------ citations to name-date form
def convert_citations(body):
    # Table rows such as "Masanneck et al.\ 2024 \cite{k}" or "Moon et al. 2019, S1 Data \cite{k}"
    body = re.sub(r"[A-Z][\w-]+ et al\.\\? (\d{4})((?:, [^&\\]*?)?) \\cite\{(\w+)\}", r"\\citet{\3}\2", body)
    # "Name et al.\ did X ... \cite{name...}" -> "\citet{key} did X ..." (drop the trailing citation of that key)
    pat = re.compile(r"\b([A-Z][a-z\-]+)( et al\.\\? | and [A-Z][a-z\-]+ )")
    pos = 0
    while True:
        m = pat.search(body, pos)
        if not m:
            break
        surname = m.group(1).lower()
        c = re.compile(r"\s?\\cite\{([^}]*)\}").search(body, m.end(), m.end() + 700)
        keys = [k.strip() for k in c.group(1).split(",")] if c else []
        hit = [k for k in keys if k.startswith(surname)]
        if not hit:
            pos = m.end()
            continue
        key = hit[0]
        rest = [k for k in keys if k != key]
        new = f"\\citet{{{key}}} "
        body = (body[:m.start()] + new + body[m.end():c.start()]
                + (f" \\cite{{{','.join(rest)}}}" if rest else "") + body[c.end():])
        pos = m.start() + len(new)
    body = re.sub(r"(\\citet\{[^}]*\}) ([:;,.)])", r"\1\2", body)
    return re.sub(r"\\cite\{", r"\\citep{", body)


# ------------------------------------------------------------------ helpers
def expand_macros(text, macros):
    vals = dict(re.findall(r"\\newcommand\{\\(\w+)\}\{(.*)\}", macros))
    return re.sub(r"\\(\w+)(\{\})?", lambda m: vals.get(m.group(1), m.group(0)), text)


def count_words(text):
    t = re.sub(r"(?<!\\)%.*", "", text)
    t = re.sub(r"\\begin\{(figure|table)\*?\}.*?\\end\{\1\*?\}", " ", t, flags=re.S)
    t = re.sub(r"\\begin\{equation\}.*?\\end\{equation\}", " ", t, flags=re.S)
    t = re.sub(r"\\label\{[^}]*\}", " ", t)
    t = re.sub(r"\\(cite[pt]?|ref)\{[^}]*\}", " x ", t)  # a citation or reference counts as one word
    t = re.sub(r"\\[A-Z][A-Za-z]*", " x ", t)  # result macros (numbers) count as one word each
    t = re.sub(r"\\[a-z]+\*?", " ", t)  # formatting commands are not words
    t = re.sub(r"[{}$~\\]", " ", t)
    return len([w for w in t.split() if re.search(r"[A-Za-z0-9]", w)])


def compile_tex(name):
    for _ in range(3):
        subprocess.run(["pdflatex", "-interaction=nonstopmode", name], cwd=OUT, capture_output=True, text=True, errors="replace")
    log = (OUT / name.replace(".tex", ".log")).read_text(encoding="latin-1")
    pages = re.search(r"Output written on .*?\((\d+) pages", log)
    return {"pages": pages.group(1) if pages else "?",
            "errors": sorted(set(re.findall(r"^! (.*)$", log, re.M))),
            "undefined": len(re.findall(r"(Citation|Reference) .* undefined", log)),
            # the template's running head and crop marks give fixed 2.5pt and 24pt boxes (also in its own sample)
            "overfull": [f"{w}pt line {ln}" for w, ln in re.findall(r"Overfull \\hbox \(([\d.]+)pt too wide\) in paragraph at lines (\d+)", log)
                         if w != "24.0"]}


def main():
    OUT.mkdir(exist_ok=True)
    for f in OUT.iterdir():
        shutil.rmtree(f) if f.is_dir() else f.unlink()
    meta = (HERE / "meta.tex").read_text(encoding="utf8")
    title = re.search(r"%%TITLE\n(.*?)\n%%", meta, re.S).group(1).strip()
    abstract = re.search(r"%%ABSTRACT\n(.*?)\n%%", meta, re.S).group(1).strip()
    keywords = re.search(r"%%KEYWORDS\n(.*)", meta, re.S).group(1).strip()
    macros = (PAPER / "results_macros.tex").read_text(encoding="utf8")

    jms = (PAPER / "mediagent_jms.tex").read_text(encoding="utf8")
    body = jms.split("\\maketitle", 1)[1].split("\\backmatter", 1)[0]
    for tikz in re.findall(r"\\input\{(figures/tikz_\w+)\}", body):
        body = body.replace(f"\\input{{{tikz}}}", (PAPER / f"{tikz}.tex").read_text(encoding="utf8"))
    body = body.replace("\\botrule", "\\bottomrule")
    body = re.sub(r"\\footnotetext\{(.*?)\}\n", r"\\par\\smallskip{\\footnotesize \1}\n", body)
    body = convert_citations(body)
    body = re.sub(r"\\begin\{(figure|table)\}(\[[^]]*\])?", r"\\begin{\1}[!htbp]", body)

    cited = []
    for g in re.findall(r"\\cite[pt]?\{([^}]*)\}", body + (HERE / "declarations.tex").read_text(encoding="utf8")):
        cited += [c.strip() for c in g.split(",")]
    cited = list(dict.fromkeys(cited))
    entries = parse_bib((PAPER / "references_all.bib").read_text(encoding="utf8"))
    missing = [c for c in cited if c not in entries]

    front = (HERE / "front.tex").read_text(encoding="utf8")
    front = front.replace("%%RESULT_MACROS%%", "% ---- result macros generated from results/ (experiments/e13_macros.py)\n" + macros)
    front = front.replace("%%TITLE%%", title).replace("%%ABSTRACT%%", abstract).replace("%%KEYWORDS%%", keywords)
    doc = (front + "\n% ---- main text\n" + body + "\n" + (HERE / "declarations.tex").read_text(encoding="utf8")
           + "\n" + bibliography([c for c in cited if c in entries], entries) + "\n\\end{document}\n")
    (OUT / "ijhtm_manuscript.tex").write_text(doc, encoding="utf8")
    (OUT / "figures").mkdir()
    for f in re.findall(r"\\includegraphics(?:\[[^]]*\])?\{([^}]+)\}", body):
        shutil.copy(PAPER / (f + ".pdf"), OUT / (f + ".pdf"))
    shutil.copy(HERE / "singlecol-new.cls", OUT / "singlecol-new.cls")

    tp = (HERE / "title_page.tex").read_text(encoding="utf8")
    tp = tp.replace("%%TITLE%%", title).replace("%%KEYWORDS%%", keywords)
    tp = tp.replace("%%ABSTRACT%%", expand_macros(abstract, macros))
    tp = tp.replace("\\url{%%REPO%%}", f"\\url{{{REPO_URL}}}" if REPO_URL else "\\fillin{repository address}")
    (OUT / "ijhtm_title_page.tex").write_text(tp, encoding="utf8")

    m = compile_tex("ijhtm_manuscript.tex")
    t = compile_tex("ijhtm_title_page.tex")
    abs_words = len(expand_macros(abstract, macros).split())
    n_kw = len([k for k in keywords.rstrip(".").split(";") if k.strip()])
    leaks = [s for s in IDENTIFYING if s.lower() in doc.lower()]
    print(f"[manuscript] pages {m['pages']} | main-text words {count_words(body)} (5,000-7,000) | abstract words {abs_words} (<150) | "
          f"keywords {n_kw} (10-15) | references {len(cited)} missing {missing} | errors {m['errors']} | undefined {m['undefined']} | "
          f"overfull {m['overfull']} | identifying strings {leaks}")
    print(f"[title page] pages {t['pages']} | errors {t['errors']} | overfull {t['overfull']} | repository {'set' if REPO_URL else 'NOT SET'}")
    for f in OUT.glob("*.*"):
        if f.suffix in (".aux", ".log", ".out", ".fff", ".ttt"):
            f.unlink()


if __name__ == "__main__":
    sys.exit(main())
