"""
Wires the individual step modules together into the page's main() flow.
This is the only module that reads session_state to decide which cards to
show and in what order — everything else just renders the card it's given.
"""
import streamlit as st

from .configure import render_configure_card
from .course_info import render_course_info_card
from .data_helpers import parse_json_sections
from .pipeline import render_error, run_pipeline
from .results import render_results
from .schedule_config import render_schedule_card
from .sidebar import render_sidebar
from .state import configure_page, init_session_state, reset_state
from .upload import handle_upload, render_upload_card


def main() -> None:
    configure_page()
    init_session_state()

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
