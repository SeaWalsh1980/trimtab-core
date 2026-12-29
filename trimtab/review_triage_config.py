"""review-triage.json: an instance's skills per review row and its item-to-row map.

The instance owns which skills answer a review type and which harness items
select which rows, because both name that instance's plugins. The package owns
the AGW-2 floor and everything that decides a run, so this file can add rows
and name skills but never lower the floor (trimtab-core ADR 0085).

The only reader of the file (ARC-3). `parse` is pure; `load` and `check` touch
the file system. Every fault is a typed `TriageConfigError` (ENG-2); the
caller fails closed on it (SEC-2.5).

    {"schema_version": 1,
     "rows":  {"5": {"recommended": ["skill"], "alternatives": ["skill"]}, ...},
     "items": {"SEC": ["6"], "REL-4": ["8"], "AGW": [], ...}}

Rows 1a, 2, 3, 4 and 6 (the AGW-2 floor) cannot be named under `rows`: their
skills are constants in the package, and a floor row has no substitute.
An `items` key is a harness prefix or a harness ID; an ID falls back to its
major (`ENG-6.1` to `ENG-6`) and then to its prefix.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

FILE = "review-triage.json"
SCHEMA_VERSION = 1
MAX_BYTES = 64 * 1024

# The AGW-2 floor: the three required passes (code-review, trimtab-review,
# security-review). Their skills are constants in trimtab.review_triage.
FLOOR_ROWS = ("1a", "2", "3", "4", "6")
CONFIGURABLE_ROWS = ("1b", "5", "7", "8", "9", "10", "11", "12", "13", "14", "15", "16")
ALL_ROWS = frozenset(FLOOR_ROWS) | frozenset(CONFIGURABLE_ROWS)
# Rows an `items` entry may select. A floor row is allowed there: it only adds a reason.
TOP = {"schema_version", "rows", "items"}
ROW_KEYS = {"recommended", "alternatives"}
SKILL = re.compile(r"^[a-z0-9][a-z0-9:_-]{0,63}$")
KEY = re.compile(r"^[A-Z][A-Z0-9]{1,11}(?:-[A-Z][A-Z0-9]*)*(?:-\d+(?:\.\d+)*)?$")
MAX_SKILLS = 8
MAX_ROWS_PER_ITEM = 8


class TriageConfigError(Exception):
    """review-triage.json is missing where it is required, unreadable or invalid."""


@dataclass(frozen=True)
class RowSkills:
    recommended: tuple[str, ...] = ()
    alternatives: tuple[str, ...] = ()


@dataclass(frozen=True)
class TriageConfig:
    """The validated file plus the instance's harness ID set it was checked against."""

    harness_ids: frozenset[str]
    rows: Mapping[str, RowSkills]
    items: Mapping[str, tuple[str, ...]]

    def skills(self, row: str) -> RowSkills:
        return self.rows.get(row, RowSkills())

    def rows_for(self, item: str) -> tuple[str, ...] | None:
        """The rows a harness item selects, or None when no key covers it."""
        major = re.sub(r"\.\d+(?:\.\d+)*$", "", item)
        prefix = item.split("-", 1)[0]
        for key in (item, major, prefix):
            if key in self.items:
                return self.items[key]
        return None

    def uncovered(self) -> list[str]:
        return sorted(i for i in self.harness_ids if self.rows_for(i) is None)


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise TriageConfigError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _skills(where: str, value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > MAX_SKILLS:
        raise TriageConfigError(f"{where} must be a list of at most {MAX_SKILLS} skill names")
    for name in value:
        if not isinstance(name, str) or not SKILL.fullmatch(name):
            raise TriageConfigError(f"{where} holds a skill name that does not match {SKILL.pattern}")
    if len(set(value)) != len(value):
        raise TriageConfigError(f"{where} names a skill twice")
    return tuple(value)


def _row(row: str, value: object) -> RowSkills:
    where = f"rows.{row}"
    if row in FLOOR_ROWS:
        raise TriageConfigError(f"{where} is an AGW-2 floor row; its skill is fixed and cannot be set here")
    if row not in ALL_ROWS:
        raise TriageConfigError(f"{where} is not a review row")
    if not isinstance(value, dict):
        raise TriageConfigError(f"{where} must be an object")
    unknown = sorted(set(value) - ROW_KEYS)
    if unknown:
        raise TriageConfigError(f"{where} has unknown key(s): {', '.join(unknown)}")
    recommended = _skills(f"{where}.recommended", value["recommended"]) if "recommended" in value else ()
    alternatives = _skills(f"{where}.alternatives", value["alternatives"]) if "alternatives" in value else ()
    if set(recommended) & set(alternatives):
        raise TriageConfigError(f"{where} names a skill as both recommended and an alternative")
    return RowSkills(recommended, alternatives)


def _known_key(key: str, harness_ids: frozenset[str]) -> bool:
    if key in harness_ids:
        return True
    return "-" not in key and any(i.startswith(key + "-") for i in harness_ids)


def parse(text: str, harness_ids: frozenset[str]) -> TriageConfig:
    """The file's text as a TriageConfig, checked against the instance's HARNESS.md IDs."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise TriageConfigError(f"{FILE} is larger than {MAX_BYTES} bytes")
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as err:
        raise TriageConfigError(f"{FILE} is not JSON ({err.msg} at line {err.lineno})") from err
    if not isinstance(data, dict):
        raise TriageConfigError(f"{FILE} must be a JSON object")
    unknown = sorted(set(data) - TOP)
    if unknown:
        raise TriageConfigError(f"{FILE} has unknown key(s): {', '.join(unknown)}")
    missing = sorted(TOP - set(data))
    if missing:
        raise TriageConfigError(f"{FILE} lacks key(s): {', '.join(missing)}")
    version = data["schema_version"]
    if isinstance(version, bool) or version != SCHEMA_VERSION:
        raise TriageConfigError(f"{FILE} schema_version must be {SCHEMA_VERSION}")
    if not isinstance(data["rows"], dict) or not isinstance(data["items"], dict):
        raise TriageConfigError(f"{FILE} `rows` and `items` must be objects")
    rows = {row: _row(row, value) for row, value in data["rows"].items()}
    items: dict[str, tuple[str, ...]] = {}
    for key, value in data["items"].items():
        if not KEY.fullmatch(key) or not _known_key(key, harness_ids):
            raise TriageConfigError(f"items key {key!r} is not a HARNESS.md prefix or ID")
        if not isinstance(value, list) or len(value) > MAX_ROWS_PER_ITEM:
            raise TriageConfigError(f"items.{key} must be a list of at most {MAX_ROWS_PER_ITEM} rows")
        for row in value:
            if not isinstance(row, str) or row not in ALL_ROWS:
                raise TriageConfigError(f"items.{key} names a row that is not a review row")
        if len(set(value)) != len(value):
            raise TriageConfigError(f"items.{key} names a row twice")
        items[key] = tuple(value)
    return TriageConfig(harness_ids, rows, items)


def harness_ids(instance: Path) -> frozenset[str]:
    """The IDs the instance's HARNESS.md lists. A missing or empty index is an error."""
    from trimtab.registry import harness  # it needs PyYAML, which a guard reading `possible_skills` does not have

    path = Path(instance) / harness.FILENAME
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise TriageConfigError(f"{harness.FILENAME} cannot be read ({type(err).__name__})") from err
    ids = harness.listed_ids(text)
    if not ids:
        raise TriageConfigError(f"{harness.FILENAME} lists no items")
    return frozenset(ids)


def _read(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise TriageConfigError(f"{FILE} is not a regular file")
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_BYTES + 1)  # bounded: never read more than the limit allows
        if len(raw) > MAX_BYTES:
            raise TriageConfigError(f"{FILE} is larger than {MAX_BYTES} bytes")
        return raw.decode("utf-8")
    except UnicodeDecodeError as err:
        raise TriageConfigError(f"{FILE} is not UTF-8") from err
    except OSError as err:
        raise TriageConfigError(f"{FILE} cannot be read ({type(err).__name__})") from err


def load(instance: Path) -> TriageConfig | None:
    """The instance's config, or None when it has no file (floor-only runs, no error)."""
    path = Path(instance) / FILE
    try:
        os.lstat(path)  # a dangling symlink exists here; Path.exists() would call it absent
    except FileNotFoundError:
        return None  # the only "no file": any other fault below is an error, not an absence
    except OSError as err:
        raise TriageConfigError(f"{FILE} cannot be examined ({type(err).__name__})") from err
    return parse(_read(path), harness_ids(instance))


def possible_skills(instance: Path) -> frozenset[str]:
    """Every skill the file names for any row: more than one diff selects, and never fewer. Read without the
    harness index, so a guard can tell a skill that can be no pass at all from one that needs a triage run
    (ADR 0063 Amendment 9). No file names none."""
    path = Path(instance) / FILE
    try:
        os.lstat(path)
    except FileNotFoundError:
        return frozenset()
    except OSError as err:
        raise TriageConfigError(f"{FILE} cannot be examined ({type(err).__name__})") from err
    try:
        data = json.loads(_read(path), object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as err:
        raise TriageConfigError(f"{FILE} is not JSON ({err.msg} at line {err.lineno})") from err
    if not isinstance(data, dict) or not isinstance(data.get("rows"), dict):
        raise TriageConfigError(f"{FILE} `rows` must be an object")
    found = [_row(row, value) for row, value in data["rows"].items()]
    return frozenset(s for r in found for s in (*r.recommended, *r.alternatives))


def check(instance: Path) -> TriageConfig | None:
    """For `trimtab instance --check`: no file is fine (floor-only runs); a file must be valid
    and cover every HARNESS.md ID. Returns None when there is no file."""
    config = load(instance)
    if config is None:
        return None
    gaps = config.uncovered()
    if gaps:
        shown = ", ".join(gaps[:10]) + (f" and {len(gaps) - 10} more" if len(gaps) > 10 else "")
        raise TriageConfigError(f"{FILE} covers no rows for HARNESS.md item(s): {shown}")
    return config
