"""Text clean-up and comparison keys for names typed by users (English and Bangla)."""

import unicodedata


def clean_text(value: str) -> str:
    """Display form: trimmed, inner spaces collapsed, one Unicode form (NFC)."""
    return " ".join(unicodedata.normalize("NFC", value).split())


def match_key(value: str) -> str:
    """Comparison key: two names that differ only in case, spacing or Unicode form match.

    Computed in Python so it does not depend on the database collation.
    """
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def clean_name(value: str, *, max_length: int | None = None) -> str:
    """Display form of a required name; ``ValueError`` when blank, too long or unprintable.

    Joiners (category Cf) are allowed because Bangla spelling needs them, but not on their own.
    """
    name = clean_text(value)
    kinds = [unicodedata.category(ch) for ch in name]
    if "Cc" in kinds:
        raise ValueError("Control characters are not allowed")
    if all(kind == "Cf" or kind.startswith("Z") for kind in kinds):
        raise ValueError("Cannot be blank")
    if max_length is not None and len(name) > max_length:
        raise ValueError(f"Cannot be longer than {max_length} characters")
    return name
