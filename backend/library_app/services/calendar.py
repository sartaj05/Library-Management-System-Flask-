"""Small iCalendar feed builder for reservation pickup windows."""

from datetime import datetime, timedelta, timezone


def _escape(value):
    return str(value or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def _utc(value):
    parsed = datetime.fromisoformat(str(value).replace(" ", "T"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def reservation_calendar(rows, calendar_name="Library pickup reservations"):
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Library Management System//Reservations//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(calendar_name)}",
    ]
    for row in rows:
        expires = _utc(row["expires_at"])
        starts = expires - timedelta(days=2)
        description = (
            f"Pick up {row['title']} at {row['branch']} before {expires.isoformat()} UTC."
            f" Copy: {row['accession'] or 'assigned at the service desk'}."
        )
        lines.extend((
            "BEGIN:VEVENT",
            f"UID:reservation-{row['reservation_id']}@library-management-system",
            f"DTSTAMP:{now}",
            f"DTSTART:{starts.strftime('%Y%m%dT%H%M%SZ')}",
            f"DTEND:{expires.strftime('%Y%m%dT%H%M%SZ')}",
            f"SUMMARY:{_escape('Library pickup: ' + row['title'])}",
            f"DESCRIPTION:{_escape(description)}",
            f"LOCATION:{_escape(row['branch'])}",
            "END:VEVENT",
        ))
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
