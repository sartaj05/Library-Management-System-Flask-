"""Small, dependency-free locale and timezone helpers for staff pages."""

from datetime import datetime, timezone as utc_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SUPPORTED_LOCALES = ("en", "hi", "es")
SUPPORTED_TIMEZONES = (
    "UTC", "Asia/Kolkata", "Asia/Singapore", "Europe/London", "America/New_York", "America/Los_Angeles",
)
TRANSLATIONS = {
    "hi": {
        "Library staff": "लाइब्रेरी स्टाफ", "Menu": "मेन्यू", "Online catalog": "ऑनलाइन कैटलॉग",
        "Labels": "लेबल", "Overdue": "विलंबित", "Fines": "जुर्माना", "Reservations": "आरक्षण",
        "Reports": "रिपोर्ट", "Analytics": "विश्लेषण", "Export jobs": "एक्सपोर्ट जॉब",
        "Scheduled reports": "शेड्यूल रिपोर्ट", "Stocktaking": "स्टॉक जाँच", "Acquisitions": "खरीद",
        "Semesters": "सेमेस्टर", "Branches": "शाखाएँ", "Staff accounts": "स्टाफ खाते",
        "Permissions": "अनुमतियाँ", "Audit log": "ऑडिट लॉग", "Loan rules": "लोन नियम",
        "Renewal requests": "नवीनीकरण अनुरोध", "Import records": "रिकॉर्ड आयात", "School integration": "स्कूल एकीकरण",
        "Sign out": "साइन आउट", "Staff preferences": "स्टाफ प्राथमिकताएँ",
    },
    "es": {
        "Library staff": "Personal de biblioteca", "Menu": "Menú", "Online catalog": "Catálogo en línea",
        "Labels": "Etiquetas", "Overdue": "Vencidos", "Fines": "Multas", "Reservations": "Reservas",
        "Reports": "Informes", "Analytics": "Analítica", "Export jobs": "Exportaciones",
        "Scheduled reports": "Informes programados", "Stocktaking": "Inventario", "Acquisitions": "Adquisiciones",
        "Semesters": "Semestres", "Branches": "Sucursales", "Staff accounts": "Cuentas del personal",
        "Permissions": "Permisos", "Audit log": "Registro de auditoría", "Loan rules": "Reglas de préstamo",
        "Renewal requests": "Solicitudes de renovación", "Import records": "Importar registros", "School integration": "Integración escolar",
        "Sign out": "Cerrar sesión", "Staff preferences": "Preferencias del personal",
    },
}


def timezone_or_utc(name):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, TypeError):
        return utc_timezone.utc


def translate(text, locale="en"):
    return TRANSLATIONS.get(locale, {}).get(text, text)


def local_datetime(value, timezone_name="UTC"):
    if not value:
        return ""
    if isinstance(value, datetime):
        parsed = value
    else:
        raw = str(value).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=utc_timezone.utc)
    return parsed.astimezone(timezone_or_utc(timezone_name)).strftime("%Y-%m-%d %H:%M %Z")
