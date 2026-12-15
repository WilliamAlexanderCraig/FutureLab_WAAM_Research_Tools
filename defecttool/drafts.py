"""Draft JSON: build the extraction prompt, and check a draft's structure."""

from __future__ import annotations

import json
from pathlib import Path

from . import ROOT
from .vocab import Vocab

PROMPT_FILE = ROOT / "prompts" / "extract.md"

TIMINGS = {"in_situ", "between_layers", "post_print"}
PURPOSES = {"detection", "characterisation"}
RESULTS = {"detected", "missed", "partial"}
PAPER_TYPES = {"experiment", "review", "thesis", "conference", "other"}
FACT_LISTS = ("defect", "causes", "detections", "mitigations")


def build_prompt(vocab: Vocab, pdf_file: str) -> str:
    """The extraction instructions with the current vocabulary filled in."""
    lines = []
    for kind, label in [("defect", "Defect types"), ("material", "Materials"),
                        ("process", "Processes"), ("sensor", "Sensors")]:
        lines.append(f"- **{label}:** " + "; ".join(vocab.names(kind)))
    return PROMPT_FILE.read_text().replace("{VOCAB}", "\n".join(lines)).replace("{PDF_FILE}", pdf_file)


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def structure_errors(draft: dict) -> list[str]:
    """Problems that make a draft unusable (missing keys, wrong types, bad enum values)."""
    errs: list[str] = []
    paper = draft.get("paper")
    if not isinstance(paper, dict):
        return ["missing 'paper' object"]
    if not paper.get("title"):
        errs.append("paper.title is empty")
    if paper.get("paper_type") not in PAPER_TYPES:
        errs.append(f"paper.paper_type must be one of {sorted(PAPER_TYPES)}")
    examples = draft.get("examples")
    if not isinstance(examples, list):
        return errs + ["'examples' must be a list"]

    for i, ex in enumerate(examples, start=1):
        where = f"example {i}"
        if not ex.get("defect_type"):
            errs.append(f"{where}: defect_type is empty")
        if ex.get("induced") not in (True, False, None):
            errs.append(f"{where}: induced must be true, false or null")
        if not ex.get("defect"):
            errs.append(f"{where}: needs at least one 'defect' fact saying what was observed")
        for list_name in FACT_LISTS:
            facts = ex.get(list_name) or []
            if not isinstance(facts, list):
                errs.append(f"{where}: {list_name} must be a list")
                continue
            for j, fact in enumerate(facts, start=1):
                fw = f"{where} {list_name}[{j}]"
                if list_name == "detections":
                    if not fact.get("sensor"):
                        errs.append(f"{fw}: sensor is empty")
                    if fact.get("timing") not in TIMINGS:
                        errs.append(f"{fw}: timing must be one of {sorted(TIMINGS)}")
                    if fact.get("purpose") not in PURPOSES:
                        errs.append(f"{fw}: purpose must be one of {sorted(PURPOSES)}")
                    if fact.get("result") not in RESULTS:
                        errs.append(f"{fw}: result must be one of {sorted(RESULTS)}")
                elif not fact.get("text"):
                    errs.append(f"{fw}: text is empty")
                ev = fact.get("evidence")
                if not ev:
                    errs.append(f"{fw}: no evidence")
                    continue
                for k, item in enumerate(ev, start=1):
                    if not isinstance(item.get("page"), int) or not item.get("quote"):
                        errs.append(f"{fw} evidence[{k}]: needs an integer page and a quote")
    return errs
