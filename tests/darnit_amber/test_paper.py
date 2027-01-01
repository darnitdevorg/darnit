"""`darnit-amber describe --paper`: the paper's setup and results text, and what a model cited about it (#1522)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from darnit_amber import cli
from darnit_amber.describe import describe
from darnit_amber.paper import (
    PAPER_CONTROL,
    PAPER_TEXT_FILE,
    find_paper,
    focused_excerpt,
    paper_text,
    statements_from_report,
    write_paper_text,
)
from darnit_amber.utils import RunError

from .test_amber_runs import amber  # noqa: F401 - the fixture: a repository, a fake witness, one key-signed run

PAPER = """1 Introduction
We study a thing. Prior work is cited.

4 Experimental Setup
All experiments ran on one NVIDIA A100 (40 GB) with an Intel Xeon 8358 CPU and 256 GB RAM, on Ubuntu 22.04
with Python 3.10.12 and PyTorch 2.1.0. We train for 50 epochs with batch size 64 and seed 0.

5 Related Work
Many papers exist. None of this matters for repeating the experiment.

6 Results
Our model reaches 91.2% accuracy on CIFAR-10 (Table 2), 0.4 points above the baseline.
Training took 3.5 hours.

7 Conclusion
We conclude. The code is available online.
"""


def _pdf(path: Path, text: str) -> Path:
    """A one-page PDF with `text` in it, written with pypdf so extract_text reads it back."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    lines = text.replace("(", "\\(").replace(")", "\\)").split("\n")
    body = "BT /F1 10 Tf 12 TL 40 760 Td " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
    stream = DecodedStreamObject()
    stream.set_data(body.encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as f:
        writer.write(f)
    return path


def test_excerpt_keeps_setup_and_results_and_drops_the_rest() -> None:
    excerpt = focused_excerpt([(1, PAPER)])
    assert "[page 1] 4 Experimental Setup" in excerpt
    assert "NVIDIA A100" in excerpt and "PyTorch 2.1.0" in excerpt
    assert "91.2% accuracy" in excerpt
    assert "Related Work" not in excerpt and "Many papers exist" not in excerpt
    assert "We conclude" not in excerpt


def test_excerpt_keeps_keyword_sentences_outside_sections() -> None:
    text = "2 Method\nWe describe the approach. It uses an Intel Xeon with 64 GB RAM. Nothing else here.\n"
    excerpt = focused_excerpt([(3, text)])
    assert "[page 3] 2 Method" not in excerpt or "Intel Xeon" in excerpt
    assert "Intel Xeon with 64 GB RAM" in excerpt


def test_excerpt_respects_the_limit() -> None:
    text = "6 Results\n" + ("The accuracy is 90%. " * 2000)
    excerpt = focused_excerpt([(1, text)], limit=500)
    assert len(excerpt) <= 501 and excerpt.startswith("[page 1] 6 Results")


def test_tex_markup_is_stripped() -> None:
    tex = "\\section{Experimental Setup}\nWe ran on \\emph{Ubuntu} 22.04 with Python 3.10~\\cite{x}.\n% a comment with GPU\n"
    excerpt = focused_excerpt([(1, tex)])
    assert "Experimental Setup" in excerpt and "Ubuntu  22.04" in excerpt.replace("Ubuntu 22.04", "Ubuntu  22.04")
    assert "cite" not in excerpt and "comment with GPU" not in excerpt


def test_paper_text_reads_pdf_tex_and_refuses_others(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path / "paper.pdf", "4 Experimental Setup\nUbuntu 22.04 with Python 3.10.12.\n")
    pages = paper_text(pdf)
    assert pages[0][0] == 1 and "Python 3.10.12" in pages[0][1]
    tex = tmp_path / "main.tex"
    tex.write_text("\\section{Results}\n91.2% accuracy.\n")
    assert paper_text(tex) == [(1, tex.read_text())]
    (tmp_path / "paper.docx").write_bytes(b"x")
    with pytest.raises(RunError, match="a paper is a"):
        paper_text(tmp_path / "paper.docx")


def test_find_paper_by_usual_names(tmp_path: Path) -> None:
    assert find_paper(tmp_path) is None
    (tmp_path / "other.pdf").write_bytes(b"%PDF")
    assert find_paper(tmp_path) == tmp_path / "other.pdf"  # the only pdf
    (tmp_path / "second.pdf").write_bytes(b"%PDF")
    assert find_paper(tmp_path) is None  # ambiguous
    (tmp_path / "paper.pdf").write_bytes(b"%PDF")
    assert find_paper(tmp_path) == tmp_path / "paper.pdf"


def test_write_paper_text_writes_the_excerpt_into_the_bundle(tmp_path: Path) -> None:
    bundle = tmp_path / ".amber"
    paper = tmp_path / "paper.md"
    paper.write_text(PAPER)
    section = write_paper_text(bundle, paper)
    assert (bundle / PAPER_TEXT_FILE).read_text() == focused_excerpt([(1, PAPER)])
    assert section["source"] == str(paper) and len(section["sha256"]) == 64
    assert section["pages"] == 1 and section["statements"] is None
    assert section["excerpt_chars"] < section["text_chars"]


def test_write_paper_text_refuses_a_paper_without_text(tmp_path: Path) -> None:
    paper = tmp_path / "paper.md"
    paper.write_text("\n\n")
    with pytest.raises(RunError, match="no text found"):
        write_paper_text(tmp_path / ".amber", paper)


def _report(path: Path, entry: dict) -> Path:
    path.write_text(
        json.dumps({"harness_version": "1.0", "controls": [{"control_id": "RE-01.01", "status": "PASS"}, entry]})
    )
    return path


def test_statements_from_a_positive_judgment(tmp_path: Path) -> None:
    report = _report(
        tmp_path / "report.json",
        {
            "control_id": PAPER_CONTROL,
            "status": "PENDING",
            "candidate": {
                "verdict": "pass",
                "model": "anthropic:claude",
                "reasoning": "stated",
                "cited_evidence": ["[page 1] on Ubuntu 22.04"],
            },
        },
    )
    s = statements_from_report(report)
    assert s["verdict"] == "pass" and s["cited"] == ["[page 1] on Ubuntu 22.04"] and s["rejected"] == []


def test_statements_from_a_rejected_judgment(tmp_path: Path) -> None:
    report = _report(
        tmp_path / "report.json",
        {
            "control_id": PAPER_CONTROL,
            "status": "WARN",
            "message": "Model judgment rejected: citation not found",
            "evidence": {
                "invalid_judgment": {
                    "verdict": "pass",
                    "reasoning": "made up",
                    "cited_evidence": ["not in the text"],
                    "model": "m",
                }
            },
        },
    )
    s = statements_from_report(report)
    assert s["cited"] == [] and s["rejected"] == ["not in the text"] and s["status"] == "WARN"


def test_statements_need_the_control_in_the_report(tmp_path: Path) -> None:
    report = _report(tmp_path / "report.json", {"control_id": "RE-02.01", "status": "PASS"})
    with pytest.raises(RunError, match="no result for RE-02.04"):
        statements_from_report(report)


def test_describe_with_paper_and_report(amber, tmp_path: Path) -> None:  # noqa: F811
    paper = amber["art"] / "paper.md"
    paper.write_text(PAPER)
    report = _report(
        tmp_path / "report.json",
        {
            "control_id": PAPER_CONTROL,
            "status": "PENDING",
            "candidate": {
                "verdict": "pass",
                "model": "m",
                "reasoning": "ok",
                "cited_evidence": ["[page 1] Ubuntu 22.04"],
            },
        },
    )
    descriptor, text = describe(amber["bundle"], amber["id"], write=True, paper=Path("."), report=report)
    assert descriptor["paper"]["source"] == str(paper)
    assert descriptor["paper"]["statements"]["cited"] == ["[page 1] Ubuntu 22.04"]
    assert (amber["bundle"] / PAPER_TEXT_FILE).exists()
    assert "**Paper states** (verbatim, as cited by m):\n  - [page 1] Ubuntu 22.04" in text
    stored = json.loads((amber["bundle"] / "runs" / amber["id"] / "paper.json").read_text())
    assert stored["paper"]["sha256"] == descriptor["paper"]["sha256"]


def test_describe_with_paper_but_no_report_says_not_read_yet(amber) -> None:  # noqa: F811
    paper = amber["art"] / "paper.md"
    paper.write_text(PAPER)
    _, text = describe(amber["bundle"], amber["id"], paper=paper)
    assert "**Paper states:** not read yet" in text


def test_describe_report_without_paper_is_an_error(amber, tmp_path: Path) -> None:  # noqa: F811
    with pytest.raises(RunError, match="--report needs --paper"):
        describe(amber["bundle"], amber["id"], report=tmp_path / "r.json")


def test_cli_paper_flag_finds_the_paper_next_to_the_bundle(amber, capsys) -> None:  # noqa: F811
    (amber["art"] / "paper.md").write_text(PAPER)
    assert cli.main(["describe", "--bundle", str(amber["bundle"]), "--paper"]) == 0
    assert "**Paper:** `" in capsys.readouterr().out
    assert cli.main(["describe", "--bundle", str(amber["bundle"]), "--report", "x.json"]) == 1
    assert "--report needs --paper" in capsys.readouterr().err
