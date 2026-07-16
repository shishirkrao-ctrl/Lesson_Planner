import streamlit as st
import pandas as pd
import tempfile
import os

from Extractor import generate_syllabus_json
from syllabus_processor import process_syllabus


# ----------------------------------------------------
# PAGE CONFIGURATION
# ----------------------------------------------------

st.set_page_config(
    page_title="Syllabus Hours Extractor",
    page_icon="📘",
    layout="wide"
)

st.title("📘 Syllabus Hours Extractor")
st.write(
    "Upload a syllabus .txt file and the matching lecture-notes PDF. "
    "The app builds a topic skeleton from the text, sends it plus the PDF "
    "to Gemini to fill in difficulty/hours, scales the hours to your "
    "per-unit targets, and displays the result."
)


# ----------------------------------------------------
# FILE UPLOAD
# ----------------------------------------------------

col_txt, col_pdf = st.columns(2)

with col_txt:
    txt_file = st.file_uploader("Choose a syllabus TXT file", type=["txt"])

with col_pdf:
    pdf_file = st.file_uploader("Choose the lecture-notes PDF", type=["pdf"])


if txt_file is not None and pdf_file is not None:

    st.success("✅ Files Uploaded Successfully")

    st.write("### File Details")

    col1, col2 = st.columns(2)

    with col1:
        st.write("**Syllabus:**", txt_file.name, f"({round(txt_file.size / 1024, 2)} KB)")

    with col2:
        st.write("**Lecture notes:**", pdf_file.name, f"({round(pdf_file.size / 1024, 2)} KB)")

    st.divider()

    if st.button("📖 Extract Syllabus"):
        # Build the skeleton (Step 1 only) as soon as the txt is available, so
        # we know the unit names and can show hour-target inputs for them.
        try:
            txt_bytes = txt_file.getvalue()
            syllabus_text = txt_bytes.decode("utf-8")
            syllabus = generate_syllabus_json(syllabus_text)
            st.session_state["syllabus"] = syllabus
            # Clear any previously completed syllabus from an earlier upload/run.
            st.session_state.pop("completed_syllabus", None)
        except UnicodeDecodeError as e:
            st.error(f"❌ Could not read TXT file: {e}")

    # ----------------------------------------------------
    # Target hours per unit + trigger Gemini fill-in
    # (kept outside the "Extract Syllabus" button block so the
    # widgets persist across reruns, e.g. when a number_input changes)
    # ----------------------------------------------------

    if "syllabus" in st.session_state and st.session_state["syllabus"]:
        syllabus = st.session_state["syllabus"]
        unit_names = list(syllabus.keys())

        st.write("### 🎯 Target hours per unit")
        st.caption(
            "Gemini estimates raw relative hours per topic from the PDF; these "
            "targets are then used to scale each unit's topics so the total "
            "never exceeds the limit you set here."
        )

        unit_limits = {}
        cols = st.columns(min(len(unit_names), 4) or 1)
        for i, unit_name in enumerate(unit_names):
            with cols[i % len(cols)]:
                unit_limits[unit_name] = st.number_input(
                    unit_name,
                    min_value=0.0,
                    value=12.0,
                    step=0.5,
                    key=f"limit_{unit_name}"
                )

        st.divider()

        # ----------------------------------------------------
        # Step 2: Send skeleton + PDF to Gemini, fill in
        # difficulty/lecture_hours, and scale+cap to the unit targets.
        # ----------------------------------------------------

        if st.button("🤖 Fill Hours & Difficulty with Gemini"):
            tmp_pdf_path = None
            try:
                with st.spinner("Uploading PDF to Gemini and filling in hours/difficulty... this can take a minute."):
                    # process_syllabus() expects a path on disk for the PDF,
                    # so persist the uploaded file to a temp file.
                    with tempfile.NamedTemporaryFile(
                        delete=False, suffix=".pdf"
                    ) as tmp_pdf:
                        tmp_pdf.write(pdf_file.getvalue())
                        tmp_pdf_path = tmp_pdf.name

                    completed_syllabus = process_syllabus(
                        skeleton_json=syllabus,
                        pdf_path=tmp_pdf_path,
                        unit_limits=unit_limits
                    )

                st.session_state["completed_syllabus"] = completed_syllabus
                st.success("✅ Hours and difficulty filled in and scaled successfully!")
            except Exception as e:
                st.error(f"❌ Gemini processing failed: {e}")
            finally:
                if tmp_pdf_path and os.path.exists(tmp_pdf_path):
                    os.remove(tmp_pdf_path)

    # ----------------------------------------
    # Build + offer a CSV download (persists across reruns)
    # Layout: each unit's name on its own row, followed by that
    # unit's topics and their hours, e.g.:
    #
    #   Unit 1: Introduction
    #   Topic,Lecture Hours
    #   Overview,2.5
    #   History,3.0
    #
    #   Unit 2: Data Structures
    #   Topic,Lecture Hours
    #   Arrays,4.0
    #   ...
    # ----------------------------------------

    if "completed_syllabus" in st.session_state and st.session_state["completed_syllabus"]:
        completed = st.session_state["completed_syllabus"]

        st.divider()
        st.write("## ✅ Topics & Hours")

        for unit_name, unit_data in completed.items():
            subtopics = unit_data.get("Subtopics", []) if isinstance(unit_data, dict) else []
            total_hours = sum(float(sub.get("lecture_hours", 0)) for sub in subtopics)

            # Look up this unit's cap (if any) so we can flag over/under at a glance.
            cap = st.session_state.get(f"limit_{unit_name}")

            label = f"📂 {unit_name} — {total_hours:.1f} hrs"
            if cap is not None:
                label += f" / {cap:.1f} hrs cap"
                if total_hours > cap + 1e-9:
                    label = "🚨 " + label + "  (OVER CAP)"

            with st.expander(label, expanded=True):
                if subtopics:
                    rows = []
                    for sub in subtopics:
                        topic_name = sub.get("name") or sub.get("Topic") or sub.get("topic") or ""
                        hours = sub.get("lecture_hours", "")
                        rows.append({"Topic": topic_name, "Lecture Hours": hours})
                    df = pd.DataFrame(rows)
                    st.dataframe(df, use_container_width=True, hide_index=True)
                else:
                    st.write("No topics found for this unit.")

        import io
        import csv

        buffer = io.StringIO()
        writer = csv.writer(buffer)

        for unit_name, unit_data in completed.items():
            subtopics = unit_data.get("Subtopics", []) if isinstance(unit_data, dict) else []

            # Unit name as its own header row.
            writer.writerow([unit_name])
            writer.writerow(["Topic", "Lecture Hours"])

            for sub in subtopics:
                topic_name = sub.get("name") or sub.get("Topic") or sub.get("topic") or ""
                hours = sub.get("lecture_hours", "")
                writer.writerow([topic_name, hours])

            # Blank row between units for readability.
            writer.writerow([])

        st.divider()
        st.download_button(
            label="⬇️ Download topics & hours (CSV)",
            data=buffer.getvalue(),
            file_name="syllabus_hours.csv",
            mime="text/csv"
        )
