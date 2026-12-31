"""
The paper that goes with an artifact: its text, the part of it a model should read, and what a model cited.

`darnit-amber describe --paper` (darnit #1522) turns the paper into `<bundle>/paper.txt`: the sections and
sentences that describe how the experiment was run and what it reported, under the size one `llm_eval`
consultation reads (10,000 characters, darnit #805). The amber control RE-02.04 gives that file to a model
and asks whether the paper states what is needed to repeat the experiment; the model's answer is accepted
only with verbatim citations, and those citations are what `describe` keeps as `paper.statements`.

Only the text is selected here, by headings and keywords; nothing is summarized or rewritten.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .utils import RunError

PAPER_TEXT_FILE = "paper.txt"
PAPER_CONTROL = "RE-02.04"
# Names tried, in this order, when no paper is given.
PAPER_CANDIDATES = ("paper.pdf", "paper/paper.pdf", "paper.tex", "paper/main.tex", "main.tex", "paper.md")
# What one llm_eval consultation reads of a file (darnit.core.llm_step.CONSULTATION_MAX_CHARS).
EXCERPT_MAX_CHARS = 10_000
# A whole paper's text is not kept beyond this; the excerpt is what matters.
TEXT_MAX_CHARS = 2_000_000

# Section headings that describe how the experiment was run or what it reported.
_SECTION = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*\.?\s+)?(?P<title>(?:experimental\s+)?(?:setup|settings|methodology|method|evaluation|"
    r"implementation|environment|results?|reproducib\w+|artifact(?:\s+\w+)*|hardware|software|datasets?|"
    r"benchmarks?|configuration|baselines?|parameters|hyper-?parameters))\b[^\n]{0,60}$",
    re.IGNORECASE | re.MULTILINE,
)
# Sentences worth keeping wherever they are.
_KEYWORD = re.compile(
    r"\b(?:GPU|GPUs|CPU|CPUs|TPU|GHz|cores?|RAM|GB|GiB|TB|NVIDIA|AMD|Intel|Xeon|EPYC|A100|H100|V100|RTX|"
    r"Ubuntu|Debian|CentOS|Fedora|Windows|macOS|Linux|kernel|Docker|container|Python\s*\d|PyTorch|TensorFlow|"
    r"JAX|CUDA|cuDNN|numpy|scipy|version\s+\d|v\d+\.\d+|seed|seeds|epochs?|batch\s+size|learning\s+rate|"
    r"dataset|datasets|trained\s+on|evaluated\s+on|accuracy|F1|precision|recall|AUC|BLEU|perplexity|"
    r"latency|throughput|runtime|wall-?clock|hours?|minutes?|average|mean|std|standard\s+deviation|"
    r"Table\s+\d|Figure\s+\d|\d+(?:\.\d+)?\s*%)\b"
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(])")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_paper(checkout: Path) -> Path | None:
    """The paper in a checkout, by its usual names, or None."""
    for name in PAPER_CANDIDATES:
        candidate = checkout / name
        if candidate.is_file():
            return candidate
    pdfs = sorted(p for p in checkout.glob("*.pdf") if p.is_file())
    return pdfs[0] if len(pdfs) == 1 else None


def paper_text(path: Path) -> list[tuple[int, str]]:
    """The paper's text as (page number, text) pairs; one page for a .tex or .md file."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover - the dependency is declared
            raise RunError("reading a PDF needs pypdf: install darnit-amber with its dependencies") from exc
        try:
            reader = PdfReader(str(path))
            pages = [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
        except Exception as exc:  # pypdf raises its own hierarchy; a broken PDF is a plain error here
            raise RunError(f"cannot read {path}: {exc}") from exc
    elif suffix in (".tex", ".md", ".txt", ".rst"):
        pages = [(1, path.read_text(encoding="utf-8", errors="replace"))]
    else:
        raise RunError(f"{path}: a paper is a .pdf, .tex, .md, .rst or .txt file")
    total = 0
    kept: list[tuple[int, str]] = []
    for number, text in pages:
        if total >= TEXT_MAX_CHARS:
            break
        kept.append((number, text[: TEXT_MAX_CHARS - total]))
        total += len(text)
    return kept


def _strip_tex(text: str) -> str:
    """Drop comments and the most common markup, keep the words (good enough to find sections and sentences)."""
    text = re.sub(r"(?<!\\)%.*", "", text)
    text = re.sub(r"\\(?:sub)*section\*?\{([^}]*)\}", r"\n\1\n", text)
    text = re.sub(r"\\(?:cite|ref|label|url|href)\{[^}]*\}", "", text)
    text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", text)
    return re.sub(r"[{}~]", " ", text)


def _flush(out: list[str], number: int, block: list[str]) -> None:
    if block:
        out.append(f"[page {number}] " + " ".join(s.strip() for s in block if s.strip()))
        block.clear()


def focused_excerpt(pages: list[tuple[int, str]], limit: int = EXCERPT_MAX_CHARS) -> str:
    """The sentences a model should read: those under a relevant heading, and those with environment or result words.

    Each kept block starts with `[page N]`. Headings count from where they appear to the next heading of any
    kind, so a long "Results" section is kept whole until the limit; keyword sentences fill what is left.
    """
    under_heading: list[str] = []
    keyword_hits: list[str] = []
    for number, raw in pages:
        text = _strip_tex(raw) if "\\" in raw else raw
        text = re.sub(r"[ \t]+", " ", text)
        in_section = False
        block: list[str] = []
        for line in text.split("\n"):
            stripped = line.strip()
            if not stripped:
                continue
            heading = len(stripped) < 80 and _SECTION.match(stripped) is not None
            other_heading = re.match(r"^\s*\d+(?:\.\d+)*\.?\s+[A-Z][^\n]{0,60}$", stripped) is not None
            if heading:
                _flush(under_heading, number, block)
                in_section = True
                block.append(stripped)
                continue
            if other_heading and in_section:
                _flush(under_heading, number, block)
                in_section = False
            if in_section:
                block.append(stripped)
            else:
                for sentence in _SENTENCE.split(stripped):
                    if _KEYWORD.search(sentence):
                        keyword_hits.append(f"[page {number}] {sentence.strip()}")
        _flush(under_heading, number, block)

    out: list[str] = []
    size = 0
    for chunk in under_heading + keyword_hits:
        if size + len(chunk) + 2 > limit:
            if not out:  # one very long section: keep its head
                out.append(chunk[: limit - 2])
            break
        out.append(chunk)
        size += len(chunk) + 2
    return "\n\n".join(out) + ("\n" if out else "")


def write_paper_text(bundle: Path, paper: Path) -> dict[str, Any]:
    """Write `<bundle>/paper.txt` (the focused excerpt) and return the paper section of the descriptor."""
    pages = paper_text(paper)
    excerpt = focused_excerpt(pages)
    if not excerpt.strip():
        raise RunError(f"{paper}: no text found (a scanned PDF has none to read)")
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / PAPER_TEXT_FILE).write_text(excerpt, encoding="utf-8")
    return {
        "source": str(paper),
        "sha256": sha256_file(paper),
        "pages": len(pages),
        "text_chars": sum(len(t) for _, t in pages),
        "excerpt": PAPER_TEXT_FILE,
        "excerpt_chars": len(excerpt),
        "statements": None,
    }


def statements_from_report(report: Path, control_id: str = PAPER_CONTROL) -> dict[str, Any]:
    """What the model cited about the paper, from a `darnit harness --format json` report (darnit #805 rules).

    A positive judgment reaches the report as a PASS candidate with `cited_evidence`: sentences that are
    verbatim in the excerpt, or the judgment would have been rejected. Anything else is reported as is.
    """
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RunError(f"cannot read the harness report {report}: {exc}") from exc
    controls = data.get("controls") if isinstance(data, dict) else None
    entry = next((c for c in controls or [] if isinstance(c, dict) and c.get("control_id") == control_id), None)
    if entry is None:
        raise RunError(
            f"{report} has no result for {control_id}; run `darnit harness <checkout> -f amber --format json`"
        )
    candidate = entry.get("candidate") or {}
    invalid = (entry.get("evidence") or {}).get("invalid_judgment") or {}
    return {
        "report": str(report),
        "status": entry.get("status"),
        "verdict": candidate.get("verdict") or invalid.get("verdict"),
        "model": candidate.get("model") or invalid.get("model"),
        "cited": list(candidate.get("cited_evidence") or []),
        "rejected": list(invalid.get("cited_evidence") or []) if invalid else [],
        "reasoning": candidate.get("reasoning") or invalid.get("reasoning") or entry.get("message"),
    }
