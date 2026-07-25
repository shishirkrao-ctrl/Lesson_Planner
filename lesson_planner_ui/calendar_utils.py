"""
Calendar / holiday helpers.

Everything here is plain date arithmetic (no Streamlit, no session state):
which weekdays a course teaches on, which calendar dates are public
holidays, how long an ISA exam window runs for, and which dates are left
over for actual teaching once holidays and ISAs are excluded.
"""
from datetime import date, timedelta

try:
    import holidays as _holidays_lib
    HOLIDAYS_AVAILABLE = True
except ImportError:
    HOLIDAYS_AVAILABLE = False

ISA_SPAN_DAYS = 6  # an ISA occupies this many *valid* working days

# ISAs are institution-wide exam windows, not this particular course's class
# schedule — they run Monday-Saturday (only Sunday is a non-working day) and
# skip public holidays, regardless of how many days/week THIS course meets.
ISA_WORKING_WEEKDAYS = set(range(6))  # Mon=0 ... Sat=5, Sunday(6) excluded


def get_teaching_weekdays(classes_per_week: int) -> list:
    """
    Picks which weekdays classes happen on, starting Monday, e.g.
    classes_per_week=5 -> Mon-Fri, classes_per_week=6 -> Mon-Sat.
    (python weekday(): Monday=0 ... Sunday=6)
    """
    n = max(0, min(int(classes_per_week or 0), 7))
    return list(range(n))


def compute_public_holidays(start_date: date, end_date: date, country_code: str = "IN") -> tuple:
    """Returns (sorted list of holiday dates in range, library_available: bool)."""
    if not HOLIDAYS_AVAILABLE or start_date is None or end_date is None or start_date > end_date:
        return [], HOLIDAYS_AVAILABLE
    try:
        years = range(start_date.year, end_date.year + 1)
        country_holidays = _holidays_lib.country_holidays(country_code, years=years)
        found = sorted(d for d in country_holidays.keys() if start_date <= d <= end_date)
        return found, True
    except Exception:
        return [], False


def compute_isa_end_date(
    isa_start_date: date,
    holiday_dates: list,
    span_days: int = ISA_SPAN_DAYS,
    max_lookahead_days: int = 90,
) -> date:
    """
    An ISA runs for `span_days` valid working days counting forward from
    isa_start_date. A day counts only if it's Mon-Sat AND not a public
    holiday — Sundays and holidays are skipped over, pushing the end date
    further out. (This is intentionally independent of the course's own
    classes_per_week: ISAs are scheduled institution-wide, not per-course.)

    e.g. ISA starts Monday and Thursday is a holiday: Mon,Tue,Wed count (3),
    Thu is skipped (holiday), Fri,Sat count (5), Sun is skipped (non-working),
    so the 6th valid day lands on the *next* Monday.
    """
    if isa_start_date is None:
        return None
    holidays_set = set(holiday_dates)

    valid_count = 0
    last_valid = isa_start_date
    d = isa_start_date
    for _ in range(max_lookahead_days):
        if d.weekday() in ISA_WORKING_WEEKDAYS and d not in holidays_set:
            valid_count += 1
            last_valid = d
            if valid_count >= span_days:
                break
        d += timedelta(days=1)
    return last_valid


def isa_date_range(isa_start_date: date, isa_end_date: date) -> list:
    """All calendar dates from start to end inclusive (used to block the whole
    exam window out of the teaching calendar, not just its two endpoints)."""
    if isa_start_date is None or isa_end_date is None or isa_end_date < isa_start_date:
        return [d for d in (isa_start_date,) if d is not None]
    days = (isa_end_date - isa_start_date).days
    return [isa_start_date + timedelta(days=i) for i in range(days + 1)]


def compute_teaching_dates(
    start_date: date,
    end_date: date,
    classes_per_week: int,
    holiday_dates: list,
    isa_dates: list,
) -> list:
    """All calendar dates between start and end (inclusive) that fall on a
    teaching weekday and are not a public holiday or an ISA exam date."""
    if start_date is None or end_date is None or start_date > end_date:
        return []
    weekdays = set(get_teaching_weekdays(classes_per_week))
    excluded = set(holiday_dates) | set(isa_dates)
    dates = []
    d = start_date
    while d <= end_date:
        if d.weekday() in weekdays and d not in excluded:
            dates.append(d)
        d += timedelta(days=1)
    return dates
