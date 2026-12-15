"""Pure CSV-shaping unit tests (no I/O, no store)."""

from __future__ import annotations

from voiceai.modules.lead_lists.static_methods import mapping_targets_phone, parsed_rows_from_csv


def test_mapping_targets_phone_true_when_a_column_maps_to_phone() -> None:
    assert mapping_targets_phone({"Mobile": "phone", "Full Name": "name"}) is True


def test_mapping_targets_phone_false_when_no_column_maps_to_phone() -> None:
    assert mapping_targets_phone({"Full Name": "name"}) is False


def test_parsed_rows_from_csv_maps_columns_to_targets() -> None:
    csv_text = "Mobile,Full Name,City\n+911234567890,Asha,Pune\n"
    rows = parsed_rows_from_csv(csv_text, {"Mobile": "phone", "Full Name": "name", "City": "city"})
    assert rows == [{"phone": "+911234567890", "name": "Asha", "custom_fields": {"city": "Pune"}}]


def test_parsed_rows_from_csv_drops_blank_phone_rows() -> None:
    csv_text = "Mobile,Full Name\n,Asha\n+911234567890,Bala\n"
    rows = parsed_rows_from_csv(csv_text, {"Mobile": "phone", "Full Name": "name"})
    assert [row["phone"] for row in rows] == ["+911234567890"]


def test_parsed_rows_from_csv_ignores_unmapped_columns() -> None:
    csv_text = "Mobile,Notes\n+911234567890,ignored\n"
    rows = parsed_rows_from_csv(csv_text, {"Mobile": "phone"})
    assert rows == [{"phone": "+911234567890", "name": None, "custom_fields": {}}]


def test_parsed_rows_from_csv_empty_data_rows_answers_empty_list() -> None:
    assert parsed_rows_from_csv("Mobile,Full Name\n", {"Mobile": "phone", "Full Name": "name"}) == []
