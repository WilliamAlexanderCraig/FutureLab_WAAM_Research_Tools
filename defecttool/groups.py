"""Groups of defects and sensors (vocab/groups.yaml), for the collapsible matrix and the Examples filters."""

from __future__ import annotations

from collections import defaultdict

import yaml

from . import VOCAB_DIR
from .vocab import key

FILE = VOCAB_DIR / "groups.yaml"
OTHER = "Other"


class Groups:
    def __init__(self, data: dict):
        self.order: dict[str, list[str]] = {}
        self._of: dict[tuple[str, str], str] = {}
        for kind in ("defect", "sensor"):
            groups = data.get(kind) or {}
            self.order[kind] = [g for g in groups if g != OTHER] + [OTHER]
            for g, names in groups.items():
                for n in names or []:
                    self._of[(kind, key(n))] = g
        self.categories = {str(k).lower(): v for k, v in (data.get("sensor_categories") or {}).items()}

    @classmethod
    def load(cls, path=FILE) -> "Groups":
        return cls(yaml.safe_load(path.read_text()) if path.exists() else {})

    def of(self, kind: str, name: str | None, category: str | None = None) -> str:
        """The group a defect or sensor belongs to: as listed, else (sensors) by category, else Other."""
        if not name:
            return OTHER
        g = self._of.get((kind, key(name)))
        if g:
            return g
        if kind == "sensor" and category and category.lower() in self.categories:
            return self.categories[category.lower()]
        return OTHER

    def listed(self, kind: str, name: str) -> bool:
        return (kind, key(name)) in self._of

    def arrange(self, kind: str, names, category=None) -> list[tuple[str, list[str]]]:
        """[(group, [members])] in the file's order, members sorted, empty groups left out."""
        out: dict[str, list[str]] = defaultdict(list)
        for n in names:
            out[self.of(kind, n, (category or {}).get(n))].append(n)
        order = self.order[kind] + sorted(g for g in out if g not in self.order[kind])
        return [(g, sorted(out[g], key=str.lower)) for g in order if out.get(g)]

    def members(self, kind: str, group: str, names, category=None) -> list[str]:
        """Which of these names are in the group (for filtering by group)."""
        return [n for n in names if self.of(kind, n, (category or {}).get(n)) == group]
