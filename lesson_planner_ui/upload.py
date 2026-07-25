"""
Step 2 — upload the syllabus + lecture notes (+ lab syllabus), and hand the
syllabus off to the backend extractors to build the topic "skeleton".

This is the only module that calls into Extracting/, other than pipeline.py
which calls the notes-processing side of the backend.
"""
import html

import streamlit as st

# --- backend (unchanged) ----------------------------------------------------
from Extracting.Extractor import generate_syllabus_json
from Extracting.PD_Extractor import generate_syllabus_json_from_pdf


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
