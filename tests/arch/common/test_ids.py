"""Opaque id minting shared across modules (spec 0005, C2)."""

from voiceai.common.ids import new_id, new_secure_id


def test_ids_carry_the_prefix_and_unique_suffixes() -> None:
    """Prefixed, unique, log-readable identifiers."""
    first, second = new_id("usr"), new_id("usr")

    assert first.startswith("usr_") and second.startswith("usr_")
    assert first != second
    assert len(first) == len("usr_") + 12
    int(first.split("_")[1], 16)  # non-hex suffix would raise


def test_secure_ids_carry_the_prefix_and_128_bits_of_suffix() -> None:
    """Bearer-credential-strength ids (session hardening pass): 32 hex chars, not 12."""
    first, second = new_secure_id("ses"), new_secure_id("ses")

    assert first.startswith("ses_") and second.startswith("ses_")
    assert first != second
    assert len(first) == len("ses_") + 32
    int(first.split("_")[1], 16)  # non-hex suffix would raise
