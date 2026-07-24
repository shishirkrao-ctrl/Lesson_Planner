"""
Lesson Planner — frontend

Turns a syllabus (TXT or PDF) + matching lecture-notes PDF(s) into a lesson
plan with hours allocated per topic and a class-by-class schedule. This file
is the UI layer only: every call into the actual pipeline (skeleton
building, Gemini enrichment, hour scaling) is delegated to the untouched
backend modules below. No pipeline logic lives in this file — only
presentation, state, and layout.
"""

import html
import math
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

# --- backend (unchanged) ---------------------------------------------------
from Extracting.Extractor import generate_syllabus_json
from Extracting.PD_Extractor import generate_syllabus_json_from_pdf
from syllabus_processor import process_syllabus

try:
    import holidays as _holidays_lib
    _HOLIDAYS_AVAILABLE = True
except ImportError:
    _HOLIDAYS_AVAILABLE = False

# =============================================================================
# PAGE CONFIG + STYLES
# =============================================================================

st.set_page_config(
    page_title="Lesson Planner",
    page_icon="▍",
    layout="wide",
    initial_sidebar_state="expanded",
)


def _inject_css() -> None:
    css_path = Path(__file__).parent / "styles.css"
    if css_path.exists():
        try:
            st.markdown(f"<style>{css_path.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)
        except OSError:
            pass


_inject_css()

# =============================================================================
# CONSTANTS
# =============================================================================

DEFAULT_UNIT_HOURS = 12.0
STEP_LABELS = [
    (1, "course details"),
    (2, "source files"),
    (3, "schedule"),
    (4, "hour targets"),
    (5, "lesson plan"),
]

# =============================================================================
# SESSION STATE
# =============================================================================

_DEFAULTS = {
    "skeleton": None,
    "sections": None,
    "full_json": None,
    "error": None,
    "source_signature": None,
    "uploader_version": 0,
    "schedule_config": None,
    "course_info": None,
    "lab_syllabus_info": None,
}
for _k, _v in _DEFAULTS.items():
    st.session_state.setdefault(_k, _v)


def reset_state(keep_course_info: bool = False) -> None:
    version = st.session_state.get("uploader_version", 0) + 1
    saved_course_info = st.session_state.get("course_info") if keep_course_info else None
    for k, v in _DEFAULTS.items():
        st.session_state[k] = v
    st.session_state["uploader_version"] = version
    if keep_course_info:
        st.session_state["course_info"] = saved_course_info


def current_step() -> int:
    if st.session_state["full_json"]:
        return 5
    if st.session_state["schedule_config"]:
        return 4
    if st.session_state["skeleton"]:
        return 3
    if st.session_state["course_info"]:
        return 2
    return 1


# =============================================================================
# DATA HELPERS
# =============================================================================


def _topic_name(item) -> str:
    if isinstance(item, str):
        return item.strip()
    return (item.get("name") or item.get("Topic") or item.get("topic") or "").strip()


def _topic_hours(item):
    if isinstance(item, str):
        return None
    return item.get("lecture_hours")


def _topic_difficulty(item):
    if isinstance(item, str):
        return None
    return item.get("difficulty")


def parse_json_sections(data: dict) -> list:
    """Turns the completed syllabus JSON into [{heading, topics: [...]}, ...]."""
    sections = []
    for unit_name, unit_data in data.items():
        subtopics = unit_data.get("Subtopics", []) if isinstance(unit_data, dict) else []
        topics = []
        for item in subtopics:
            name = _topic_name(item)
            if not name:
                continue
            hours = _topic_hours(item)
            if hours is None:
                hours = 0
            topics.append({"name": name, "hours": hours, "difficulty": _topic_difficulty(item)})
        sections.append({"heading": unit_name, "topics": topics})
    return sections


def build_hours_table(sections: list):
    rows = []
    for section in sections:
        for t in section["topics"]:
            raw_hours = t["hours"] if t["hours"] is not None else 0
            rows.append(
                {
                    "Unit": section["heading"],
                    "Topic": t["name"],
                    "Lecture Hours": raw_hours,
                    "Lecture Minutes": raw_hours * 60,
                    "Difficulty": t["difficulty"] if t["difficulty"] is not None else "",
                }
            )
    topic_df = pd.DataFrame(
        rows, columns=["Unit", "Topic", "Lecture Hours", "Lecture Minutes", "Difficulty"]
    )

    if topic_df.empty:
        unit_totals_df = pd.DataFrame(columns=["Unit", "Total Hours"])
    else:
        unit_totals_df = (
            topic_df.groupby("Unit", sort=False)["Lecture Hours"]
            .sum()
            .reset_index()
            .rename(columns={"Lecture Hours": "Total Hours"})
        )
    return topic_df, unit_totals_df


def build_class_schedule(topic_hours_df: pd.DataFrame, minutes_per_class: float = 60.0) -> pd.DataFrame:
    """
    Lays every topic out on a single minute timeline back-to-back, in the
    order they appear in topic_hours_df, then slices that timeline into
    "classes" of length `minutes_per_class`. A topic is listed in a class
    whenever its [start, end) interval overlaps that class's interval, so a
    topic that spills over a class boundary shows up in every class it
    touches.
    """
    minutes_per_class = float(minutes_per_class) if minutes_per_class else 60.0
    if minutes_per_class <= 0:
        minutes_per_class = 60.0

    intervals = []
    current_time = 0.0

    for _, row in topic_hours_df.iterrows():
        try:
            minutes = float(row["Lecture Minutes"])
        except (TypeError, ValueError):
            minutes = 0.0
        start = current_time
        end = current_time + minutes
        intervals.append({"Unit": row["Unit"], "Topic": row["Topic"], "start": start, "end": end})
        current_time = end

    total_classes = math.ceil(round(current_time / minutes_per_class, 6)) if current_time > 0 else 0

    class_rows = []
    for class_num in range(1, total_classes + 1):
        class_start = (class_num - 1) * minutes_per_class
        class_end = class_num * minutes_per_class
        topics_in_class = [
            iv["Topic"] for iv in intervals if iv["start"] < class_end and iv["end"] > class_start
        ]
        class_rows.append(
            {"Class": class_num, "Topics": ", ".join(topics_in_class) if topics_in_class else "-"}
        )

    return pd.DataFrame(class_rows, columns=["Class", "Topics"])


# =============================================================================
# CALENDAR / HOLIDAY HELPERS
# =============================================================================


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
    if not _HOLIDAYS_AVAILABLE or start_date is None or end_date is None or start_date > end_date:
        return [], _HOLIDAYS_AVAILABLE
    try:
        years = range(start_date.year, end_date.year + 1)
        country_holidays = _holidays_lib.country_holidays(country_code, years=years)
        found = sorted(d for d in country_holidays.keys() if start_date <= d <= end_date)
        return found, True
    except Exception:
        return [], False


ISA_SPAN_DAYS = 6  # an ISA occupies this many *valid* working days

# ISAs are institution-wide exam windows, not this particular course's class
# schedule — they run Monday-Saturday (only Sunday is a non-working day) and
# skip public holidays, regardless of how many days/week THIS course meets.
ISA_WORKING_WEEKDAYS = set(range(6))  # Mon=0 ... Sat=5, Sunday(6) excluded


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


# =============================================================================
# RENDER: SIDEBAR
# =============================================================================


def render_sidebar() -> None:
    with st.sidebar:
        st.markdown(
            """
            <div class="sh-brand">
                <span class="sh-brand-mark">&#9615;</span>
                <div>
                    <div class="sh-brand-name">Lesson Planner</div>
                    <div class="sh-brand-tag">syllabus &rarr; lesson plan</div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        step = current_step()
        rows = []
        for num, label in STEP_LABELS:
            if num < step:
                cls, mark = "done", "&#10003;"
            elif num == step:
                cls, mark = "active", "&#8250;"
            else:
                cls, mark = "pending", "&middot;"
            rows.append(
                f'<div class="sh-step sh-step-{cls}">'
                f'<span class="sh-step-mark">[{mark}]</span>'
                f'<span class="sh-step-label">{label}</span>'
                f"</div>"
            )
        st.markdown(f'<div class="sh-tracker">{"".join(rows)}</div>', unsafe_allow_html=True)

        if st.session_state["skeleton"]:
            n_units = len(st.session_state["skeleton"])
            n_topics = sum(len(v.get("Subtopics", [])) for v in st.session_state["skeleton"].values())
            st.markdown(
                f"""
                <div class="sh-stat-block">
                    <div class="sh-stat"><span class="sh-stat-label">units</span><span class="sh-stat-value">{n_units}</span></div>
                    <div class="sh-stat"><span class="sh-stat-label">topics</span><span class="sh-stat-value">{n_topics}</span></div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        if st.button("\u21ba  start over", key="reset_btn", width="stretch"):
            reset_state()
            st.rerun()


# =============================================================================
# RENDER: STEP 1 — UPLOAD
# =============================================================================


def render_course_info_card() -> None:
    existing = st.session_state.get("course_info")
    defaults = existing or {}

    with st.container(border=True):
        st.markdown('<div class="sh-card-title">Course details</div>', unsafe_allow_html=True)
        st.markdown(
            '<p class="sh-hint">A few basics before we get into the syllabus. Courses with 5 '
            "credits are treated as having a lab component.</p>",
            unsafe_allow_html=True,
        )

        with st.form("course_info_form", border=False):
            col1, col2 = st.columns(2)
            with col1:
                course_name = st.text_input("Course name", value=defaults.get("course_name", ""))
            with col2:
                course_code = st.text_input("Course code", value=defaults.get("course_code", ""))
            credits = st.number_input(
                "Number of credits",
                min_value=1,
                max_value=10,
                step=1,
                value=int(defaults.get("credits", 3)),
            )
            submitted = st.form_submit_button("Next", type="primary")

        if submitted:
            if not course_name.strip() or not course_code.strip():
                st.session_state["error"] = "please fill in both the course name and course code."
            else:
                has_lab = int(credits) == 5
                new_info = {
                    "course_name": course_name.strip(),
                    "course_code": course_code.strip(),
                    "credits": int(credits),
                    "has_lab": has_lab,
                }
                # credit count changed the lab requirement -> source files / schedule
                # collected under the old assumption are no longer valid, start those over
                if existing and existing.get("has_lab") != has_lab:
                    reset_state(keep_course_info=False)
                st.session_state["course_info"] = new_info
                st.session_state["error"] = None
            st.rerun()

        if existing:
            lab_note = " &middot; includes lab component" if existing.get("has_lab") else ""
            st.markdown(
                f'<p class="sh-hint">&#10003; {html.escape(existing["course_name"])} '
                f'({html.escape(existing["course_code"])}) &middot; {existing["credits"]} credits'
                f"{lab_note}</p>",
                unsafe_allow_html=True,
            )


def render_upload_card(has_lab: bool = False):
    with st.container(border=True):
        st.markdown('<div class="sh-card-title">Upload source files</div>', unsafe_allow_html=True)
        hint = "A syllabus (as text or PDF) plus one or more matching lecture-notes PDFs."
        if has_lab:
            hint += " This course carries 5 credits, so also add the lab syllabus."
        st.markdown(f'<p class="sh-hint">{hint}</p>', unsafe_allow_html=True)

        version = st.session_state["uploader_version"]

        syllabus_input_type = st.radio(
            "Syllabus input format",
            options=["TXT", "PDF"],
            horizontal=True,
            key=f"syllabus_format_{version}",
        )

        col_syllabus, col_pdf = st.columns(2, gap="medium")
        with col_syllabus:
            if syllabus_input_type == "TXT":
                syllabus_file = st.file_uploader(
                    "syllabus text file", type=["txt"], label_visibility="collapsed", key=f"txt_uploader_{version}"
                )
            else:
                syllabus_file = st.file_uploader(
                    "syllabus pdf file", type=["pdf"], label_visibility="collapsed", key=f"syllabus_pdf_uploader_{version}"
                )
        with col_pdf:
            notes_files = st.file_uploader(
                "lecture notes pdf(s)",
                type=["pdf"],
                accept_multiple_files=True,
                label_visibility="collapsed",
                key=f"notes_uploader_{version}",
            )

        lab_syllabus_file = None
        if has_lab:
            lab_syllabus_file = st.file_uploader(
                "lab syllabus (txt or pdf)",
                type=["txt", "pdf"],
                key=f"lab_syllabus_uploader_{version}",
            )

        ready = bool(syllabus_file and notes_files and (lab_syllabus_file if has_lab else True))
        if ready:
            chips = [
                f'<span class="sh-file-chip">&#10003; {html.escape(syllabus_file.name)} '
                f'<em>{round(syllabus_file.size / 1024, 1)} KB</em></span>'
            ]
            for f in notes_files:
                chips.append(
                    f'<span class="sh-file-chip">&#10003; {html.escape(f.name)} '
                    f'<em>{round(f.size / 1024, 1)} KB</em></span>'
                )
            if has_lab and lab_syllabus_file:
                chips.append(
                    f'<span class="sh-file-chip">&#10003; {html.escape(lab_syllabus_file.name)} '
                    f'<em>{round(lab_syllabus_file.size / 1024, 1)} KB</em></span>'
                )
            st.markdown(f'<div class="sh-file-row">{"".join(chips)}</div>', unsafe_allow_html=True)
        else:
            msg = "Add both the syllabus and at least one lecture-notes PDF to continue."
            if has_lab:
                msg = "Add the syllabus, at least one lecture-notes PDF, and the lab syllabus to continue."
            st.markdown(f'<p class="sh-hint">{msg}</p>', unsafe_allow_html=True)

    return syllabus_input_type, syllabus_file, notes_files, lab_syllabus_file


def _normalize_skeleton(skeleton: dict) -> dict:
    """
    generate_syllabus_json() (TXT path) returns each unit's "Subtopics" as
    a flat list of topic-name strings, while generate_syllabus_json_from_pdf()
    (PDF path) returns a list of {"name", "difficulty", "lecture_hours"}
    dicts. process_syllabus() (backend, unchanged) expects the dict shape --
    feeding it plain strings is what causes
    "'str' object has no attribute 'get'". Normalize here, in the frontend
    glue code, so both syllabus paths hand the backend the same shape.
    """
    normalized = {}
    for unit_name, unit_data in skeleton.items():
        subtopics = unit_data.get("Subtopics", []) if isinstance(unit_data, dict) else []
        new_subtopics = [
            sub if isinstance(sub, dict) else {"name": sub, "difficulty": None, "lecture_hours": None}
            for sub in subtopics
        ]
        normalized[unit_name] = {"Subtopics": new_subtopics}
    return normalized


def handle_upload(syllabus_input_type, syllabus_file, notes_files, lab_syllabus_file=None) -> None:
    notes_signature = tuple((f.name, f.size) for f in notes_files)
    lab_signature = (lab_syllabus_file.name, lab_syllabus_file.size) if lab_syllabus_file else None
    signature = (syllabus_input_type, syllabus_file.name, syllabus_file.size, notes_signature, lab_signature)
    if st.session_state["source_signature"] == signature:
        return

    st.session_state["source_signature"] = signature
    st.session_state["sections"] = None
    st.session_state["full_json"] = None
    st.session_state["error"] = None

    if lab_syllabus_file is not None:
        st.session_state["lab_syllabus_info"] = {
            "name": lab_syllabus_file.name,
            "size": lab_syllabus_file.size,
        }
    else:
        st.session_state["lab_syllabus_info"] = None

    try:
        if syllabus_input_type == "TXT":
            syllabus_text = syllabus_file.getvalue().decode("utf-8")
            skeleton = generate_syllabus_json(syllabus_text)
        else:
            skeleton = generate_syllabus_json_from_pdf(syllabus_file)
        st.session_state["skeleton"] = _normalize_skeleton(skeleton)
    except UnicodeDecodeError:
        st.session_state["skeleton"] = None
        st.session_state["error"] = f"couldn't read {syllabus_file.name} — make sure it's saved as UTF-8 text."
    except Exception as e:
        st.session_state["skeleton"] = None
        st.session_state["error"] = f"couldn't parse the syllabus: {e}"


# =============================================================================
# RENDER: STEP 2 — SEMESTER SCHEDULE DETAILS
# =============================================================================


def render_schedule_card() -> None:
    existing = st.session_state.get("schedule_config")
    has_lab = bool((st.session_state.get("course_info") or {}).get("has_lab"))

    with st.container(border=True):
        st.markdown('<div class="sh-card-title">Semester schedule details</div>', unsafe_allow_html=True)
        st.markdown(
            '<p class="sh-hint">Tell us the semester dates and class load — we\'ll work out '
            "public holidays automatically, and use them (plus your ISA start dates) to build a "
            f"dated class-by-class schedule. Each ISA is assumed to run for {ISA_SPAN_DAYS} valid "
            "working days (Mon-Sat, institution-wide — not just this course's class days) — if a "
            "holiday falls inside that window, the ISA end date is pushed forward to skip it.</p>",
            unsafe_allow_html=True,
        )

        defaults = existing or {}

        with st.form("schedule_form", border=False):
            col1, col2 = st.columns(2)
            with col1:
                sem_start = st.date_input(
                    "Semester start date", value=defaults.get("sem_start", date.today())
                )
                isa1_start = st.date_input(
                    "ISA 1 start date", value=defaults.get("isa1_start", date.today())
                )
                minutes_per_class = st.number_input(
                    "Minutes per class",
                    min_value=5.0,
                    step=5.0,
                    value=float(defaults.get("minutes_per_class", 60.0)),
                )
            with col2:
                sem_end = st.date_input(
                    "Semester end date", value=defaults.get("sem_end", date.today())
                )
                isa2_start = st.date_input(
                    "ISA 2 start date", value=defaults.get("isa2_start", date.today())
                )
                classes_per_week = st.number_input(
                    "Number of classes per week",
                    min_value=1,
                    max_value=7,
                    step=1,
                    value=int(defaults.get("classes_per_week", 5)),
                )

            labs_per_week = None
            if has_lab:
                labs_per_week = st.number_input(
                    "Number of labs per week",
                    min_value=0,
                    max_value=7,
                    step=1,
                    value=int(defaults.get("labs_per_week", 1)),
                    help="This course carries 5 credits, so it has a lab component.",
                )

            submitted = st.form_submit_button("Submit", type="primary")

        if submitted:
            if sem_end < sem_start:
                st.session_state["error"] = "semester end date can't be before the start date."
            else:
                holiday_dates, holidays_ok = compute_public_holidays(sem_start, sem_end)

                isa1_end = compute_isa_end_date(isa1_start, holiday_dates)
                isa2_end = compute_isa_end_date(isa2_start, holiday_dates)

                isa_blocked_dates = isa_date_range(isa1_start, isa1_end) + isa_date_range(
                    isa2_start, isa2_end
                )

                teaching_dates = compute_teaching_dates(
                    sem_start, sem_end, classes_per_week, holiday_dates, isa_blocked_dates
                )
                st.session_state["schedule_config"] = {
                    "sem_start": sem_start,
                    "sem_end": sem_end,
                    "isa1_start": isa1_start,
                    "isa1_end": isa1_end,
                    "isa2_start": isa2_start,
                    "isa2_end": isa2_end,
                    "minutes_per_class": minutes_per_class,
                    "classes_per_week": classes_per_week,
                    "labs_per_week": int(labs_per_week) if has_lab else None,
                    "holiday_dates": holiday_dates,
                    "holidays_ok": holidays_ok,
                    "isa_blocked_dates": isa_blocked_dates,
                    "teaching_dates": teaching_dates,
                }
                st.session_state["error"] = None
            st.rerun()

        if existing:
            n_teaching = len(existing.get("teaching_dates", []))
            minutes_per_class = existing.get("minutes_per_class", 60.0) or 60.0
            total_classes = n_teaching
            total_hours = total_classes * minutes_per_class / 60.0
            st.markdown(
                f'<p class="sh-hint">Total classes available: <b>{total_classes}</b> &nbsp;|&nbsp; '
                f"Total working hours: <b>{total_hours:g} hrs</b></p>",
                unsafe_allow_html=True,
            )
            st.markdown(
                f'<p class="sh-hint">ISA 1: <b>{existing["isa1_start"]}</b> &rarr; '
                f'<b>{existing["isa1_end"]}</b> &nbsp;|&nbsp; '
                f'ISA 2: <b>{existing["isa2_start"]}</b> &rarr; <b>{existing["isa2_end"]}</b></p>',
                unsafe_allow_html=True,
            )
            if has_lab and existing.get("labs_per_week") is not None:
                st.markdown(
                    f'<p class="sh-hint">Labs per week: <b>{existing["labs_per_week"]}</b></p>',
                    unsafe_allow_html=True,
                )


# =============================================================================
# RENDER: STEP 3 — CONFIGURE + GENERATE
# =============================================================================


def render_configure_card(skeleton: dict) -> dict:
    with st.container(border=True):
        st.markdown('<div class="sh-card-title">Set target hours per unit</div>', unsafe_allow_html=True)
        st.markdown(
            '<p class="sh-hint">Topics within each unit are weighted by difficulty, then scaled to fit the target you set here.</p>',
            unsafe_allow_html=True,
        )

        unit_names = list(skeleton.keys())
        unit_limits = {}
        n_cols = min(len(unit_names), 4) or 1
        cols = st.columns(n_cols)
        for i, unit_name in enumerate(unit_names):
            n_topics = len(skeleton[unit_name].get("Subtopics", []))
            with cols[i % n_cols]:
                st.markdown(
                    f'<div class="sh-unit-label">'
                    f'<div class="sh-unit-name">{html.escape(unit_name)}</div>'
                    f'<div class="sh-unit-count">{n_topics} topics</div></div>',
                    unsafe_allow_html=True,
                )
                unit_limits[unit_name] = st.number_input(
                    unit_name,
                    min_value=0.0,
                    value=DEFAULT_UNIT_HOURS,
                    step=0.5,
                    key=f"limit_{unit_name}",
                    label_visibility="collapsed",
                )

        total = sum(unit_limits.values())
        st.markdown(
            f'<p class="sh-total">target total&nbsp; <b>{total:g} hrs</b> &nbsp;across {len(unit_names)} units</p>',
            unsafe_allow_html=True,
        )

        generate_clicked = st.button("compile lesson plan \u2192", type="primary", key="generate_btn")
    return unit_limits, generate_clicked


# =============================================================================
# PIPELINE
# =============================================================================


def run_pipeline(skeleton: dict, notes_files, unit_limits: dict):
    tmp_pdf_paths = []
    try:
        with st.spinner(
            f"Uploading {len(notes_files)} PDF(s) to Gemini and compiling the lesson plan\u2026 this can take a minute."
        ):
            for f in notes_files:
                with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp_pdf:
                    tmp_pdf.write(f.getvalue())
                    tmp_pdf_paths.append(tmp_pdf.name)

            data = process_syllabus(skeleton_json=skeleton, pdf_paths=tmp_pdf_paths, unit_limits=unit_limits)
        return data, None

    except Exception as e:
        return None, str(e)

    finally:
        for p in tmp_pdf_paths:
            if p and os.path.exists(p):
                os.remove(p)


def render_error(message: str) -> None:
    st.markdown(
        f'<div class="sh-error"><b>generation failed.</b> {html.escape(message)} '
        f"Check your files and try again.</div>",
        unsafe_allow_html=True,
    )


# =============================================================================
# RENDER: STEP 3 — RESULTS
# =============================================================================


def render_metrics(topic_df: pd.DataFrame, unit_totals_df: pd.DataFrame) -> None:
    n_units = unit_totals_df.shape[0]
    n_topics = topic_df.shape[0]
    total_hours = topic_df["Lecture Hours"].sum() if not topic_df.empty else 0

    metrics = [("units", n_units), ("topics", n_topics), ("total hours", f"{total_hours:g}")]
    cols = st.columns(3)
    for col, (label, value) in zip(cols, metrics):
        with col:
            st.markdown(
                f'<div class="sh-metric"><div class="sh-metric-label">{label}</div>'
                f'<div class="sh-metric-value">{value}</div></div>',
                unsafe_allow_html=True,
            )


def render_unit_breakdown(sections: list) -> None:
    for section in sections:
        total_hours = sum(t["hours"] for t in section["topics"])
        with st.expander(
            f"{section['heading']}  \u00b7  {len(section['topics'])} topics  \u00b7  {total_hours:g} hrs"
        ):
            table_df = pd.DataFrame(
                [{"Topic": t["name"], "Minutes": t["hours"] * 60} for t in section["topics"]]
            )
            st.dataframe(
                table_df,
                hide_index=True,
                width="stretch",
                column_config={
                    "Topic": st.column_config.TextColumn("Topic"),
                    "Minutes": st.column_config.NumberColumn("Minutes", format="%.1f min"),
                },
            )


def compute_unit_class_blocks(topic_hours_df: pd.DataFrame, minutes_per_class: float = 60.0) -> list:
    """
    Packs each unit's topics on its OWN fresh minute timeline (unlike
    build_class_schedule, which runs one continuous timeline across all
    units) so every unit starts on a clean class boundary. Topics within a
    unit still blend across class boundaries as before.

    Returns an ordered list of {"unit", "n_classes", "class_topics"} where
    class_topics is a list of topic-strings, one per class, for that unit.
    Assumes topic_hours_df's rows are grouped by unit (contiguous), which is
    how build_hours_table produces it.
    """
    minutes_per_class = float(minutes_per_class) if minutes_per_class else 60.0
    if minutes_per_class <= 0:
        minutes_per_class = 60.0

    blocks = []
    current_unit = None
    current_rows = []

    def flush(unit_name, rows):
        local_time = 0.0
        intervals = []
        for row in rows:
            try:
                minutes = float(row["Lecture Minutes"])
            except (TypeError, ValueError):
                minutes = 0.0
            s = local_time
            e = local_time + minutes
            intervals.append((row["Topic"], s, e))
            local_time = e
        n_classes = math.ceil(round(local_time / minutes_per_class, 6)) if local_time > 0 else 0
        class_topics = []
        for j in range(1, n_classes + 1):
            cstart = (j - 1) * minutes_per_class
            cend = j * minutes_per_class
            topics = [t for (t, s, e) in intervals if s < cend and e > cstart]
            class_topics.append(", ".join(topics) if topics else "-")
        blocks.append({"unit": unit_name, "n_classes": n_classes, "class_topics": class_topics})

    for _, row in topic_hours_df.iterrows():
        if current_unit is None:
            current_unit, current_rows = row["Unit"], [row]
        elif row["Unit"] == current_unit:
            current_rows.append(row)
        else:
            flush(current_unit, current_rows)
            current_unit, current_rows = row["Unit"], [row]
    if current_unit is not None:
        flush(current_unit, current_rows)
    return blocks


def build_buffered_schedule(topic_hours_df: pd.DataFrame, minutes_per_class: float, checkpoints: list) -> tuple:
    """
    Lays units out class-by-class (see compute_unit_class_blocks), but no
    unit is ever allowed to straddle or start inside an ISA window: whichever
    unit doesn't fully fit before a checkpoint gets deferred — together with
    every unit after it — to start right after that ISA, and whatever gap is
    left over beforehand is filled with explicit Buffer rows.

    checkpoints: list of (idx, label, isa_start, isa_end) sorted by idx,
    where idx = number of real teaching classes before that ISA starts.

    Returns (display_df, total_classes_used).
    """
    blocks = compute_unit_class_blocks(topic_hours_df, minutes_per_class)

    events = []  # ("unit", block_index) | ("buffer", count) | ("isa", label, start, end)
    shift = 0
    content_end = 0
    unit_i = 0

    for idx, label, s, e in checkpoints:
        while unit_i < len(blocks):
            candidate_end = content_end + blocks[unit_i]["n_classes"]
            if candidate_end <= idx:
                events.append(("unit", unit_i))
                content_end = candidate_end
                unit_i += 1
            else:
                break
        gap = idx - content_end
        if gap > 0:
            events.append(("buffer", gap))
            content_end = idx
        events.append(("isa", label, s, e))

    for j in range(unit_i, len(blocks)):
        events.append(("unit", j))
        content_end += blocks[j]["n_classes"]

    display_rows = []
    class_no = 0
    for ev in events:
        if ev[0] == "unit":
            block = blocks[ev[1]]
            for topics in block["class_topics"]:
                class_no += 1
                display_rows.append({"Class": class_no, "Topics": topics})
        elif ev[0] == "buffer":
            for _ in range(ev[1]):
                class_no += 1
                display_rows.append({"Class": class_no, "Topics": "Buffer — revision / catch-up"})
        else:  # isa marker — doesn't consume a class number
            _, label, s, e = ev
            display_rows.append({"Class": "ISA", "Topics": f"{label} week  \u00b7  {s} \u2192 {e}"})

    display_df = pd.DataFrame(display_rows, columns=["Class", "Topics"])
    display_df["Class"] = display_df["Class"].astype(str)
    return display_df, class_no


def _isa_marker_class_index(teaching_dates: list, isa_start: date) -> int:
    """How many classes (teaching dates) fall strictly before isa_start.
    The ISA-week marker gets inserted right after that many classes."""
    if isa_start is None:
        return None
    return sum(1 for d in teaching_dates if d < isa_start)


def render_schedule(topic_df: pd.DataFrame) -> pd.DataFrame:
    schedule_config = st.session_state.get("schedule_config") or {}
    minutes_per_class = schedule_config.get("minutes_per_class", 60.0)
    teaching_dates = schedule_config.get("teaching_dates", [])
    isa1_start = schedule_config.get("isa1_start")
    isa1_end = schedule_config.get("isa1_end")
    isa2_start = schedule_config.get("isa2_start")
    isa2_end = schedule_config.get("isa2_end")

    st.markdown('<div class="sh-card-title">Class-by-class schedule</div>', unsafe_allow_html=True)
    st.markdown(
        f'<p class="sh-hint">Each row is one {minutes_per_class:g}-minute class, numbered in teaching '
        "order (weekends and public holidays are already skipped). No unit starts inside or straddling "
        "an ISA window — if a unit finishes early, the leftover working days show as Buffer rows right "
        "here in the table, and the next unit starts fresh right after the ISA.</p>",
        unsafe_allow_html=True,
    )

    checkpoints = []
    idx1 = _isa_marker_class_index(teaching_dates, isa1_start)
    if idx1 is not None:
        checkpoints.append((idx1, "ISA 1", isa1_start, isa1_end))
    idx2 = _isa_marker_class_index(teaching_dates, isa2_start)
    if idx2 is not None:
        checkpoints.append((idx2, "ISA 2", isa2_start, isa2_end))
    checkpoints.sort(key=lambda c: c[0])

    display_df, n_classes = build_buffered_schedule(topic_df, minutes_per_class, checkpoints)

    if display_df.empty:
        st.markdown('<p class="sh-hint">No minutes to schedule yet.</p>', unsafe_allow_html=True)
        return display_df

    if n_classes > len(teaching_dates):
        short_by = n_classes - len(teaching_dates)
        st.markdown(
            f'<div class="sh-error"><b>heads up:</b> the topics (plus any buffer) need {n_classes} '
            f"classes but the semester only has {len(teaching_dates)} teaching day(s) available — "
            f"{short_by} class(es) fall past the semester end date. Increase class length/classes per "
            "week, extend the semester, or trim unit hour targets.</div>",
            unsafe_allow_html=True,
        )

    st.dataframe(display_df, hide_index=True, width="stretch")
    st.download_button(
        "download schedule as CSV",
        data=display_df.to_csv(index=False).encode("utf-8"),
        file_name="class_schedule.csv",
        mime="text/csv",
        key="download_schedule_csv",
    )
    return display_df


def render_results() -> None:
    sections = st.session_state["sections"]
    topic_df, unit_totals_df = build_hours_table(sections)

    with st.container(border=True):
        st.markdown('<div class="sh-card-title">Lesson plan output</div>', unsafe_allow_html=True)
        render_metrics(topic_df, unit_totals_df)

    with st.container(border=True):
        st.markdown('<div class="sh-card-title">Topics by unit</div>', unsafe_allow_html=True)
        render_unit_breakdown(sections)

    with st.container(border=True):
        render_schedule(topic_df)


# =============================================================================
# MAIN
# =============================================================================


def main() -> None:
    render_sidebar()

    st.markdown('<h1 class="sh-title">Turn a syllabus into a lesson plan</h1>', unsafe_allow_html=True)
    st.markdown(
        '<p class="sh-subtitle">Upload a syllabus (text or PDF) and its matching lecture notes. '
        "We'll structure the topics, score their difficulty against the notes, "
        "and allocate hours per unit.</p>",
        unsafe_allow_html=True,
    )

    render_course_info_card()

    has_lab = bool((st.session_state.get("course_info") or {}).get("has_lab"))

    if st.session_state["course_info"]:
        syllabus_input_type, syllabus_file, notes_files, lab_syllabus_file = render_upload_card(
            has_lab=has_lab
        )

        ready = bool(syllabus_file and notes_files and (lab_syllabus_file if has_lab else True))
        if ready:
            handle_upload(syllabus_input_type, syllabus_file, notes_files, lab_syllabus_file)
        elif st.session_state["skeleton"] is not None:
            reset_state(keep_course_info=True)
            st.rerun()

        if st.session_state["skeleton"]:
            render_schedule_card()

        if st.session_state["skeleton"] and st.session_state["schedule_config"]:
            unit_limits, generate_clicked = render_configure_card(st.session_state["skeleton"])
            if generate_clicked:
                data, err = run_pipeline(st.session_state["skeleton"], notes_files, unit_limits)
                if err:
                    st.session_state["error"] = err
                else:
                    st.session_state["full_json"] = data
                    st.session_state["sections"] = parse_json_sections(data)
                    st.session_state["error"] = None
                st.rerun()

    if st.session_state["error"]:
        render_error(st.session_state["error"])

    if st.session_state["full_json"]:
        render_results()

    st.markdown(
        '<div class="sh-footer">Lesson Planner &middot; syllabus &rarr; lesson plan</div>',
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()