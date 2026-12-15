"""Controlled vocabulary: load vocab/*.yaml and map free wording onto canonical names."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import yaml

from . import VOCAB_DIR

FILES = {
    "defect": "defect_types.yaml",
    "material": "materials.yaml",
    "process": "processes.yaml",
    "sensor": "sensors.yaml",
}


def key(text: str) -> str:
    """Normalise a term for matching: lower-case, collapse spaces and hyphens."""
    return re.sub(r"[\s_\-]+", " ", str(text).strip().lower())


@dataclass
class Term:
    kind: str
    name: str
    category: str | None = None
    aliases: list[str] = field(default_factory=list)


class Vocab:
    def __init__(self, terms: list[Term]):
        self.terms = terms
        self._lookup: dict[tuple[str, str], str] = {}
        for t in terms:
            for variant in [t.name, *t.aliases]:
                self._lookup[(t.kind, key(variant))] = t.name

    @classmethod
    def load(cls, vocab_dir=VOCAB_DIR) -> "Vocab":
        terms: list[Term] = []
        for kind, fname in FILES.items():
            data = yaml.safe_load((vocab_dir / fname).read_text()) or {}
            for name, value in data.items():
                if isinstance(value, dict):
                    terms.append(Term(kind, name, value.get("category"), [str(a) for a in value.get("aliases", [])]))
                else:
                    terms.append(Term(kind, name, None, [str(a) for a in value or []]))
        return cls(terms)

    def canonical(self, kind: str, text: str | None) -> str | None:
        """Canonical name for `text`, or None if it isn't in the vocabulary."""
        if not text:
            return None
        return self._lookup.get((kind, key(text)))

    def names(self, kind: str) -> list[str]:
        return [t.name for t in self.terms if t.kind == kind]
