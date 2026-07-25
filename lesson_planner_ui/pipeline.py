"""
Bridges the UI to the backend pipeline: writes uploaded notes PDFs to temp
files (process_syllabus needs paths, not file-like objects), calls the
unchanged backend, and cleans up. Also the generic error banner.
"""
import html
import os
import tempfile

import streamlit as st

# --- backend (unchanged) ----------------------------------------------------
from syllabus_processor import process_syllabus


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
