"""ISBN metadata lookup services.

The lookup is deliberately isolated from route code so it can be replaced with
an institutional catalog provider later without changing the staff workflow.
"""

import re

import requests


class MetadataLookupError(ValueError):
    """Raised when an ISBN cannot be resolved by the metadata provider."""


ISBN_PATTERN = re.compile(r"(?:[0-9]{9}[0-9X]|[0-9]{13})")


def normalize_isbn(value):
    isbn = re.sub(r"[\s-]+", "", str(value or "").strip().upper())
    if not ISBN_PATTERN.fullmatch(isbn):
        raise MetadataLookupError("Enter a valid 10- or 13-character ISBN.")
    return isbn


def _https_url(value):
    if not isinstance(value, str):
        return ""
    return value.replace("http://", "https://", 1)


def lookup_isbn(isbn):
    """Return normalized catalog metadata from Open Library for an ISBN."""
    normalized = normalize_isbn(isbn)
    try:
        response = requests.get(
            "https://openlibrary.org/api/books",
            params={
                "bibkeys": f"ISBN:{normalized}",
                "format": "json",
                "jscmd": "data",
            },
            timeout=5,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise MetadataLookupError("The ISBN metadata service is unavailable.") from exc

    record = payload.get(f"ISBN:{normalized}") if isinstance(payload, dict) else None
    if not isinstance(record, dict):
        raise MetadataLookupError("No catalog metadata was found for that ISBN.")

    authors = record.get("authors") or []
    author_names = [
        item.get("name", "").strip()
        for item in authors
        if isinstance(item, dict) and item.get("name")
    ]
    subjects = record.get("subjects") or []
    subject_names = [
        item.get("name", "").strip()
        for item in subjects
        if isinstance(item, dict) and item.get("name")
    ]
    cover = record.get("cover") if isinstance(record.get("cover"), dict) else {}
    cover_url = next(
        (_https_url(cover.get(size)) for size in ("large", "medium", "small") if cover.get(size)),
        "",
    )
    title = str(record.get("title") or "").strip()
    if not title:
        raise MetadataLookupError("The ISBN record does not contain a title.")
    return {
        "isbn": normalized,
        "title": title,
        "author": ", ".join(author_names),
        "subject": ", ".join(subject_names[:5]),
        "cover_url": cover_url,
        "source_url": _https_url(record.get("url")) or f"https://openlibrary.org/isbn/{normalized}",
    }
