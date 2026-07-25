"""Step 3 — semester dates, ISA windows, and class load. Turns those inputs
into the concrete list of teaching dates used later by results.py."""
from datetime import date

import streamlit as st

from .calendar_utils import (
    ISA_SPAN_DAYS,
    compute_isa_end_date,
    compute_public_holidays,
    compute_teaching_dates,
    isa_date_range,
)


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
