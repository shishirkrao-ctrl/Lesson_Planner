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
from pathlib import Path

import pandas as pd
import streamlit as st

# --- backend (unchanged) ---------------------------------------------------
from Extracting.Extractor import generate_syllabus_json
from Extracting.PD_Extractor import generate_syllabus_json_from_pdf
from syllabus_processor import process_syllabus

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
STEP_LABELS = [(1, "source files"), (2, "hour targets"), (3, "lesson plan")]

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
}
for _k, _v in _DEFAULTS.items():
    st.session_state.setdefault(_k, _v)


def reset_state() -> None:
    version = st.session_state.get("uploader_version", 0) + 1
    for k, v in _DEFAULTS.items():
        st.session_state[k] = v
    st.session_state["uploader_version"] = version


def current_step() -> int:
    if st.session_state["full_json"]:
        return 3
    if st.session_state["skeleton"]:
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
            rows.append(
                {
                    "Unit": section["heading"],
                    "Topic": t["name"],
                    "Lecture Hours": t["hours"],
                    "Difficulty": t["difficulty"] if t["difficulty"] is not None else "",
                }
            )
    topic_df = pd.DataFrame(rows, columns=["Unit", "Topic", "Lecture Hours", "Difficulty"])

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


def build_class_schedule(topic_hours_df: pd.DataFrame) -> pd.DataFrame:
    """
    Lays every topic out on a single hour timeline back-to-back, in the
    order they appear in topic_hours_df, then slices that timeline into
    1-hour "classes". A topic is listed in a class whenever its
    [start, end) interval overlaps that class's [class-1, class) interval,
    so a topic that spills over a class boundary shows up in every class
    it touches.
    """
    intervals = []
    current_time = 0.0

    for _, row in topic_hours_df.iterrows():
        try:
            hours = float(row["Lecture Hours"])
        except (TypeError, ValueError):
            hours = 0.0
        start = current_time
        end = current_time + hours
        intervals.append({"Unit": row["Unit"], "Topic": row["Topic"], "start": start, "end": end})
        current_time = end

    total_classes = math.ceil(current_time) if current_time > 0 else 0

    class_rows = []
    for class_num in range(1, total_classes + 1):
        class_start = class_num - 1
        class_end = class_num
        topics_in_class = [
            iv["Topic"] for iv in intervals if iv["start"] < class_end and iv["end"] > class_start
        ]
        class_rows.append(
            {"Class": class_num, "Topics": ", ".join(topics_in_class) if topics_in_class else "-"}
        )

    return pd.DataFrame(class_rows, columns=["Class", "Topics"])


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


def render_upload_card():
    with st.container(border=True):
        st.markdown('<div class="sh-card-title">Upload source files</div>', unsafe_allow_html=True)
        st.markdown(
            '<p class="sh-hint">A syllabus (as text or PDF) plus one or more matching lecture-notes PDFs.</p>',
            unsafe_allow_html=True,
        )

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

        if syllabus_file and notes_files:
            chips = [
                f'<span class="sh-file-chip">&#10003; {html.escape(syllabus_file.name)} '
                f'<em>{round(syllabus_file.size / 1024, 1)} KB</em></span>'
            ]
            for f in notes_files:
                chips.append(
                    f'<span class="sh-file-chip">&#10003; {html.escape(f.name)} '
                    f'<em>{round(f.size / 1024, 1)} KB</em></span>'
                )
            st.markdown(f'<div class="sh-file-row">{"".join(chips)}</div>', unsafe_allow_html=True)
        else:
            st.markdown(
                '<p class="sh-hint">Add both the syllabus and at least one lecture-notes PDF to continue.</p>',
                unsafe_allow_html=True,
            )

    return syllabus_input_type, syllabus_file, notes_files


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


def handle_upload(syllabus_input_type, syllabus_file, notes_files) -> None:
    notes_signature = tuple((f.name, f.size) for f in notes_files)
    signature = (syllabus_input_type, syllabus_file.name, syllabus_file.size, notes_signature)
    if st.session_state["source_signature"] == signature:
        return

    st.session_state["source_signature"] = signature
    st.session_state["sections"] = None
    st.session_state["full_json"] = None
    st.session_state["error"] = None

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
# RENDER: STEP 2 — CONFIGURE + GENERATE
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
        total = sum(t["hours"] for t in section["topics"])
        with st.expander(f"{section['heading']}  \u00b7  {len(section['topics'])} topics  \u00b7  {total:g} hrs"):
            table_df = pd.DataFrame(
                [{"Topic": t["name"], "Hours": t["hours"]} for t in section["topics"]]
            )
            st.dataframe(
                table_df,
                hide_index=True,
                width="stretch",
                column_config={
                    "Topic": st.column_config.TextColumn("Topic"),
                    "Hours": st.column_config.NumberColumn("Hours", format="%.1f h"),
                },
            )


def render_schedule(topic_df: pd.DataFrame) -> pd.DataFrame:
    st.markdown('<div class="sh-card-title">Class-by-class schedule</div>', unsafe_allow_html=True)
    st.markdown(
        '<p class="sh-hint">Each row is one 1-hour class. A topic appears in every class its hours '
        "spill into — e.g. a 1.2 hr topic shows up in two consecutive classes.</p>",
        unsafe_allow_html=True,
    )
    schedule_df = build_class_schedule(topic_df)
    if schedule_df.empty:
        st.markdown('<p class="sh-hint">No hours to schedule yet.</p>', unsafe_allow_html=True)
    else:
        st.dataframe(schedule_df, hide_index=True, width="stretch")
        st.download_button(
            "download schedule as CSV",
            data=schedule_df.to_csv(index=False).encode("utf-8"),
            file_name="class_schedule.csv",
            mime="text/csv",
            key="download_schedule_csv",
        )
    return schedule_df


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

    syllabus_input_type, syllabus_file, notes_files = render_upload_card()

    if syllabus_file is not None and notes_files:
        handle_upload(syllabus_input_type, syllabus_file, notes_files)
    elif st.session_state["skeleton"] is not None:
        reset_state()
        st.rerun()

    if st.session_state["error"]:
        render_error(st.session_state["error"])

    if st.session_state["skeleton"]:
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

    if st.session_state["full_json"]:
        render_results()

    st.markdown(
        '<div class="sh-footer">Lesson Planner &middot; syllabus &rarr; lesson plan</div>',
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()