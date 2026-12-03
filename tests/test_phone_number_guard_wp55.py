"""WP55: no phone number in the repo can ring a real person.

The repository is public. Sample and test phone numbers must sit in a
range that can never be assigned to anyone:

* NXX-555-0100 through NXX-555-0199, reserved by the North American
  Numbering Plan for fiction; or
* area code 555, which is not assigned as a geographic area code. This
  is the repo's existing convention, e.g. dial.py's +1 555 010 xxxx
  reserved-range stand-in.

Anything else that is shaped like a phone number fails this test. The
failure names file:line only and never prints the number, so CI logs
cannot republish what the test caught.

Shapes checked: +1 followed by ten digits (any separators), (NXX) NXX-XXXX,
and NXX-NXX-XXXX / NXX.NXX.XXXX / NXX NXX XXXX with one consistent
separator. A bare run of ten digits with no +1 and no separators is
skipped on purpose: in this repo those are timestamps and IDs.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_TEXT_SUFFIXES = {
    ".py", ".md", ".txt", ".yaml", ".yml", ".json", ".html", ".js", ".css",
    ".toml", ".cfg", ".ini", ".sh", ".env.example", ".csv",
}

# Not preceded or followed by a letter, digit or hyphen, so fragments of
# UUIDs, hashes, URLs' numeric IDs and longer digit runs don't count.
_EDGE_L = r"(?<![0-9A-Za-z_-])"
_EDGE_R = r"(?![0-9A-Za-z_])"
_PATTERNS = [
    # +1 then ten digits, any of space . - ( ) between groups
    re.compile(_EDGE_L + r"\+1[ .()-]*(\d{3})[ .()-]*(\d{3})[ .-]*(\d{4})" + _EDGE_R),
    # (NXX) NXX-XXXX
    re.compile(_EDGE_L + r"\((\d{3})\)[ ]?(\d{3})[ .-](\d{4})" + _EDGE_R),
    # NXX-NXX-XXXX with one consistent separator
    re.compile(_EDGE_L + r"(\d{3})([ .-])(\d{3})\2(\d{4})" + _EDGE_R),
]


def is_unassignable(area: str, exchange: str, line: str) -> bool:
    """True for numbers no one can ever be assigned (see module doc)."""
    if exchange == "555" and "0100" <= line <= "0199":
        return True
    return area == "555"


def _groups(match: re.Match) -> tuple[str, str, str]:
    digits = [g for g in match.groups() if g and g.isdigit()]
    return digits[0], digits[1], digits[2]


def phone_numbers_in(text: str):
    """(line_number, area, exchange, line) for each phone-shaped match."""
    for lineno, line in enumerate(text.splitlines(), 1):
        seen: set[tuple[int, int]] = set()
        for pattern in _PATTERNS:
            for match in pattern.finditer(line):
                span = match.span()
                if any(s <= span[0] < e for s, e in seen):
                    continue
                seen.add(span)
                yield (lineno, *_groups(match))


def _tracked_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
        ).stdout.decode("utf-8", errors="replace")
        return [ROOT / name for name in out.split("\0") if name]
    except (OSError, subprocess.CalledProcessError):
        skip = {".git", ".venv", "__pycache__", "node_modules", "tmp"}
        return [p for p in ROOT.rglob("*") if p.is_file() and not skip & set(p.parts)]


def test_no_assignable_phone_number_in_the_repo():
    offenders: list[str] = []
    for path in _tracked_files():
        if path.suffix not in _TEXT_SUFFIXES or not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, area, exchange, line in phone_numbers_in(text):
            if not is_unassignable(area, exchange, line):
                offenders.append(f"{path.relative_to(ROOT).as_posix()}:{lineno}")
    # file:line only: the numbers themselves never reach the log.
    assert offenders == [], (
        "phone numbers outside the reserved ranges (use 555-0100..0199): "
        + ", ".join(offenders)
    )


# -- the guard's own rules --------------------------------------------------------------


def _found(text: str) -> list[tuple[str, str, str]]:
    return [(a, e, n) for _l, a, e, n in phone_numbers_in(text)]


def test_the_shapes_it_catches():
    # Made-up digits assembled at runtime so this file holds no number.
    area, exch, line = "2" + "12", "4" + "67", "2" + "938"
    for text in (
        f"+1{area}{exch}{line}",
        f"+1 {area} {exch} {line}",
        f"+1 ({area}) {exch}-{line}",
        f"({area}) {exch}-{line}",
        f"{area}-{exch}-{line}",
        f"{area}.{exch}.{line}",
        f"call {area} {exch} {line} now",
    ):
        assert _found(text) == [(area, exch, line)], text


def test_what_it_ignores():
    for text in (
        "internalDate: 1752570001234",          # a timestamp
        "2747b6cf-fa34-460c-97db-267566910000",  # a UUID tail
        "https://zoom.example.com/j/8841200000",  # a numeric URL id
        "4052081812-abc.apps.googleusercontent.com",
        "1234567890",                             # a bare digit run
        "212-467-29380",                          # too long to be a number
    ):
        assert _found(text) == [], text


def test_what_it_allows():
    assert is_unassignable("212", "555", "0100")
    assert is_unassignable("212", "555", "0199")
    assert is_unassignable("555", "010", "1010")  # dial.py's stand-in shape
    assert not is_unassignable("212", "555", "0200")
    assert not is_unassignable("212", "555", "1234")
    assert not is_unassignable("212", "467", "0150")
