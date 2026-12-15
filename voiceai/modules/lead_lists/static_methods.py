"""Pure lead_lists helpers: CSV row shaping (Feature 1).

No I/O, no clock — deterministic and unit-testable in isolation. Decoding the
uploaded bytes and reading the `field_mapping` JSON happen in the controller
(wiring); everything here takes already-decoded text and a validated mapping.
"""

from __future__ import annotations

import csv
import io
from typing import Any

from voiceai.modules.lead_lists import constants as C

__all__ = ["mapping_targets_phone", "parsed_rows_from_csv"]


def mapping_targets_phone(field_mapping: dict[str, str]) -> bool:
    """Report whether any column maps onto the mandatory `phone` target.

    Args:
        field_mapping: CSV column name -> target (`"phone"`, `"name"`, or a
            `custom_fields` key).

    Returns:
        `True` when at least one column targets `"phone"`.
    """
    return C.PHONE_TARGET in field_mapping.values()


def parsed_rows_from_csv(text: str, field_mapping: dict[str, str]) -> list[dict[str, Any]]:
    """Shape every CSV data row into a lead dict keyed by target, not column name.

    A row whose mapped phone column is blank is dropped (never minted as a
    lead with no dial target); every other mapped column rides into
    `custom_fields` under its target key, verbatim.

    Args:
        text: The decoded CSV text, header row first.
        field_mapping: CSV column name -> target. Columns absent from the
            mapping are ignored.

    Returns:
        One `{"phone": ..., "name": ... | None, "custom_fields": {...}}` dict
        per non-blank-phone data row, in file order.
    """
    rows: list[dict[str, Any]] = []
    for record in csv.DictReader(io.StringIO(text)):
        phone: str | None = None
        name: str | None = None
        custom_fields: dict[str, Any] = {}
        for column, target in field_mapping.items():
            value = (record.get(column) or "").strip()
            if target == C.PHONE_TARGET:
                phone = value or None
            elif target == C.NAME_TARGET:
                name = value or None
            elif value:
                custom_fields[target] = value
        if phone is None:
            continue
        rows.append({"phone": phone, "name": name, "custom_fields": custom_fields})
    return rows
