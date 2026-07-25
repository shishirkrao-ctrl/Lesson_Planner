"""Step 5 — render the finished lesson plan: summary metrics, topics-by-unit
breakdown, and the dated class-by-class schedule (with ISA/buffer rows)."""
import pandas as pd
import streamlit as st

from .data_helpers import build_hours_table
from .schedule_builder import build_buffered_schedule, isa_marker_class_index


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
    idx1 = isa_marker_class_index(teaching_dates, isa1_start)
    if idx1 is not None:
        checkpoints.append((idx1, "ISA 1", isa1_start, isa1_end))
    idx2 = isa_marker_class_index(teaching_dates, isa2_start)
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
