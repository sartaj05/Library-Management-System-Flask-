"""Validation schemas for JSON and form-backed API endpoints."""

from dataclasses import dataclass


class ValidationError(ValueError):
    """Raised when a client payload cannot be accepted."""


@dataclass(frozen=True)
class BookRequest:
    title: str
    author: str
    copies: int
    isbn: str
    subject: str
    branch_id: str | None


@dataclass(frozen=True)
class BorrowRequest:
    member_id: object
    institution_id: str
    accession: str
    book_id: object
    copy_id: object


@dataclass(frozen=True)
class ReturnRequest:
    reference: object
    accession: str | None
    copy_id: object


def parse_book_form(form, metadata_parser):
    title = form.get("bookTitle", "").strip()
    author = form.get("bookAuthor", "").strip()
    try:
        copies = int(form.get("availableCopies", ""))
    except ValueError as exc:
        raise ValidationError("Enter the number of copies.") from exc
    try:
        isbn, subject = metadata_parser(form.get("isbn", ""), form.get("subject", ""))
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if not title or not author or not 0 <= copies <= 1000:
        raise ValidationError("Enter a title, author, and a copy count between 0 and 1000.")
    return BookRequest(title, author, copies, isbn, subject, form.get("branch_id"))


def parse_borrow_payload(data, scanner):
    if not isinstance(data, dict):
        raise ValidationError("Enter a member ID and accession number.")
    member_id = data.get("member_id")
    if "member_label" in data:
        member_id = scanner("member", data["member_label"])
        if member_id is None:
            raise ValidationError("Scan a valid library member card.")
    copy_id = scanner("copy", data.get("copy_label"))
    if "copy_label" in data and copy_id is None:
        raise ValidationError("Scan a valid library copy label.")
    institution_id = data.get("institution_id", "")
    accession = data.get("accession", "")
    book_id = data.get("book_id")
    if (not isinstance(institution_id, str) or not isinstance(accession, str)
            or not institution_id.strip() and not str(member_id).isdigit()):
        raise ValidationError("Enter a valid member ID and accession number.")
    return BorrowRequest(member_id, institution_id.strip(), accession.strip(), book_id, copy_id)


def parse_return_payload(data, scanner):
    reference = data.get("borrow_id") if isinstance(data, dict) else None
    accession = data.get("accession") if isinstance(data, dict) else None
    copy_id = scanner("copy", data.get("copy_label")) if isinstance(data, dict) else None
    if copy_id is None and not str(reference).isdigit() and not (isinstance(accession, str) and accession.strip()):
        raise ValidationError("Enter a loan ID or copy accession number.")
    return ReturnRequest(reference, accession.strip() if isinstance(accession, str) else accession, copy_id)
