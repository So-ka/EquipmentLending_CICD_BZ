"""Date parsing and the inclusive-range rule used by both services."""
import re
from datetime import date

from .errors import ValidationError

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_date(value, field="date"):
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValidationError(
            f"'{field}' must be a date in YYYY-MM-DD format.", {"field": field}
        )
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"'{field}' is not a real calendar date.", {"field": field}) from None


def check_range(from_d, to_d):
    if from_d > to_d:
        raise ValidationError(
            "'from_date' must not be after 'to_date'.",
            {"from_date": from_d.isoformat(), "to_date": to_d.isoformat()},
        )


def ranges_overlap(a_from, a_to, b_from, b_to):
    """Inclusive ranges overlap unless one ends before the other starts."""
    return a_from <= b_to and b_from <= a_to
