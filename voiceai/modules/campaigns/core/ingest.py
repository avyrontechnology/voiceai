"""Pure, resumable CSV chunk parsing (plan section 9): bytes in, validated rows + carry-over out."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime

from voiceai.modules.campaigns import constants as C
from voiceai.modules.campaigns.core.zones import valid_zone

NON_DIGITS = re.compile(r"[^\d]")
SEPARATORS = re.compile(r"[\s\-().]")
INDIAN_MOBILE = re.compile(r"^[6-9]\d{9}$")


@dataclass
class ParsedChunk:
    """Result of parsing one chunk. `carry` is the unfinished last line to prepend to the next chunk."""

    rows: list[tuple[str, dict[str, str], dict[str, str]]] = field(default_factory=list)
    errors: list[tuple[int, str]] = field(default_factory=list)
    header: list[str] | None = None
    carry: str = ""
    next_line: int = 0


def normalize_phone(raw: str, default_cc: str = C.DEFAULT_COUNTRY_CODE) -> str | None:
    """Return strict E.164 or None. 10-digit Indian mobiles get `+default_cc`; others need `+`/`00`."""
    text = SEPARATORS.sub("", raw.strip())
    if not text:
        return None
    if text.startswith("00"):
        text = "+" + text[2:]
    if text.startswith("+"):
        digits = text[1:]
        if not digits.isdigit() or digits.startswith("0"):
            return None
    elif INDIAN_MOBILE.match(text):
        digits = default_cc + text
    else:
        return None
    if not C.MIN_PHONE_DIGITS <= len(digits) <= C.MAX_PHONE_DIGITS:
        return None
    return "+" + digits


def bad_compliance_value(meta: dict[str, str]) -> str | None:
    """Per-row error for an unusable timezone / consent timestamp (never silently ignored)."""
    if "timezone" in meta and not valid_zone(meta["timezone"]):
        return "invalid timezone"
    if "consent_at" in meta:
        try:
            datetime.fromisoformat(meta["consent_at"])
        except ValueError:
            return "invalid consent_at"
    return None


def sanitize_variable(value: str) -> str:
    """Strip spreadsheet-formula prefixes and cap length (CSV-injection defence)."""
    return value.strip().lstrip(C.INJECTION_PREFIXES)[: C.MAX_VARIABLE_LENGTH]


def parse_chunk(
    text: str, header: list[str] | None, start_line: int, *, final: bool, default_cc: str = C.DEFAULT_COUNTRY_CODE
) -> ParsedChunk:
    """Parse `text` (previous carry already prepended). Only complete lines are consumed unless `final`."""
    lines = text.split("\n")
    carry = "" if final else lines.pop()
    out = ParsedChunk(header=header, carry=carry, next_line=start_line)
    for raw in lines:
        out.next_line += 1
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        cells = next(csv.reader(io.StringIO(line)), [])
        if out.header is None:
            out.header = [c.strip().lower() for c in cells]
            if C.PHONE_COLUMN not in out.header:
                out.errors.append((out.next_line, "missing phone column"))
                out.header = None
            continue
        row = dict(zip(out.header, cells, strict=False))
        phone = normalize_phone(row.pop(C.PHONE_COLUMN, ""), default_cc)
        if phone is None:
            out.errors.append((out.next_line, "invalid phone"))
            continue
        meta = {k: row.pop(k).strip() for k in C.COMPLIANCE_COLUMNS if row.get(k, "").strip()}
        row.pop("timezone", None)
        row.pop("consent_source", None)
        row.pop("consent_at", None)
        problem = bad_compliance_value(meta)
        if problem:
            out.errors.append((out.next_line, problem))
            continue
        variables = {k: sanitize_variable(v) for k, v in list(row.items())[: C.MAX_VARIABLES] if k}
        out.rows.append((phone, variables, meta))
    return out
