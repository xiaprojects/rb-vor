"""docs/certification/requirements.md stays true to the tests it names."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "docs" / "certification" / "requirements.md").read_text()
BLOCKS = re.split(r"^### ", TEXT, flags=re.M)[1:]


def field(block, name):
    m = re.search(rf"^- \*\*{name}:\*\* (.+)$", block, re.M)
    return m.group(1) if m else None


def test_identifiers_are_unique_and_parents_exist():
    ids = [b.split(" ")[0] for b in BLOCKS]
    assert ids and len(ids) == len(set(ids))
    for b in BLOCKS:
        assert re.match(r"RB-VOR-(SYS|HLR-[A-Z]{3})-\d{3} — ", b), b[:60]
        parent = field(b, "Parent")
        assert parent == "none" or parent in ids, b[:60]
        assert (field(b, "Derived") == "yes") == (parent == "none" and "-HLR-" in b[:12])


def test_one_shall_each():
    for b in BLOCKS:
        sentence = re.search(r"^\*\*(.+)\*\*$", b, re.M).group(1)
        assert len(re.findall(r"\bshall\b", sentence)) == 1, b[:60]


def test_every_named_test_exists():
    code = "\n".join(p.read_text() for p in (ROOT / "tests").glob("test_*.py"))
    exists = set(re.findall(r"^def (test_\w+)", code, re.M))
    for b in BLOCKS:
        named = re.findall(r"`(test_\w+)`", field(b, "Tests") or "")
        assert bool(named) == (field(b, "Verification") == "test"), b[:60]
        assert set(named) <= exists, (b[:60], set(named) - exists)
