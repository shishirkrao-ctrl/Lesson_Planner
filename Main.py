import streamlit as st
import pandas as pd
import pdfplumber
import re
import tempfile
import os
import math

from Extractor import generate_syllabus_json
from syllabus_processor import process_syllabus


# ----------------------------------------------------
# HELPER: Extract text lines along with their font size
# (same logic as Generator2.py, used to detect headings)
# ----------------------------------------------------

def extract_lines_with_size(pdf_file):
    """
    Reads the PDF character-by-character and groups characters into
    visual lines, keeping track of the font size used on each line.
    Font size is what actually distinguishes headings from body text
    in most syllabus PDFs (headings are printed larger/bolder),
    which is far more reliable than guessing from punctuation.
    """
    lines = []

    with pdfplumber.open(pdf_file) as pdf:
        for page in pdf.pages:
            chars = page.chars
            grouped = {}

            for c in chars:
                key = round(c["top"], 1)
                grouped.setdefault(key, []).append(c)

            for top in sorted(grouped.keys()):
                cs = grouped[top]
                text = "".join(c["text"] for c in cs).strip()

                if not text:
                    continue

                size = max(round(c["size"], 1) for c in cs)
                lines.append((text, size))

    return lines


# ----------------------------------------------------
# HELPER: Group lines into sections using font size
# (same logic as Generator2.py)
# ----------------------------------------------------

def build_sections(lines, heading_size_threshold=12):
    """
    Any line whose font size is >= heading_size_threshold is treated
    as a new heading (unit). All lines that follow are merged into
    that section's body until the next heading appears. The merged
    body is then split into individual topics on commas.
    """
    sections = []
    current = None

    for text, size in lines:
        # Skip standalone page numbers
        if text.isdigit():
            continue

        if size >= heading_size_threshold:
            current = {"heading": text, "body": ""}
            sections.append(current)
        else:
            if current is None:
                current = {"heading": "General", "body": ""}
                sections.append(current)
            current["body"] += " " + text

    result = []
    for s in sections:
        body = re.sub(r" +", " ", s["body"]).strip()
        topics = [t.strip() for t in body.split(",") if t.strip()]
        result.append({"heading": s["heading"], "topics": topics})

    return result


# ----------------------------------------------------
# HELPER: Turn a syllabus PDF into the same skeleton shape
# that generate_syllabus_json() produces from a TXT file,
# i.e. {unit_name: {"Subtopics": [topic, topic, ...]}}
# ----------------------------------------------------

def generate_syllabus_json_from_pdf(pdf_file):
    lines = extract_lines_with_size(pdf_file)
    sections = build_sections(lines)

    skeleton = {}
    for section in sections:
        heading = section["heading"]
        topics = section["topics"]

        if not topics:
            continue

        new_subtopics = [
            {"name": name, "difficulty": None, "lecture_hours": None}
            for name in topics
        ]

        if heading in skeleton:
            skeleton[heading]["Subtopics"].extend(new_subtopics)
        else:
            skeleton[heading] = {"Subtopics": new_subtopics}

    return skeleton


# ----------------------------------------------------
# HELPER: Build a class-by-class schedule (1 class = 1 hr)
# ----------------------------------------------------

def build_class_schedule(topic_hours_df):
    """
    Lays every topic out on a single hour timeline back-to-back, in
    the order they appear in topic_hours_df, then slices that
    timeline into 1-hour "classes".

    Example:
        topic1: 0.7 hrs -> occupies hours [0.0, 0.7]
        topic2: 1.2 hrs -> occupies hours [0.7, 1.9]
        topic3: 1.1 hrs -> occupies hours [1.9, 3.0]
        topic4: 2.0 hrs -> occupies hours [3.0, 5.0]

        Class 1 = [0, 1) -> topic1, topic2
        Class 2 = [1, 2) -> topic2, topic3
        Class 3 = [2, 3) -> topic3
        Class 4 = [3, 4) -> topic4
        Class 5 = [4, 5) -> topic4

    A topic is listed in a class whenever its [start, end) interval
    overlaps that class's [class-1, class) interval, so a topic that
    spills over a class boundary shows up in every class it touches.
    """
    intervals = []
    current_time = 0.0

    for _, row in topic_hours_df.iterrows():
        hours = float(row["Lecture Hours"])
        start = current_time
        end = current_time + hours
        intervals.append(
            {
                "Unit": row["Unit"],
                "Topic": row["Topic"],
                "start": start,
                "end": end,
            }
        )
        current_time = end

    total_classes = math.ceil(current_time) if current_time > 0 else 0

    class_rows = []
    for class_num in range(1, total_classes + 1):
        class_start = class_num - 1
        class_end = class_num

        topics_in_class = [
            iv["Topic"]
            for iv in intervals
            if iv["start"] < class_end and iv["end"] > class_start
        ]

        class_rows.append(
            {
                "Class": class_num,
                "Topics": ", ".join(topics_in_class) if topics_in_class else "-",
            }
        )

    return pd.DataFrame(class_rows, columns=["Class", "Topics"])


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

syllabus_input_type = st.radio(
    "Syllabus input format",
    options=["TXT", "PDF"],
    horizontal=True,
)

col_syllabus, col_pdf = st.columns(2)

with col_syllabus:
    if syllabus_input_type == "TXT":
        txt_file = st.file_uploader("Choose a syllabus TXT file", type=["txt"])
        syllabus_pdf_file = None
    else:
        txt_file = None
        syllabus_pdf_file = st.file_uploader("Choose a syllabus PDF file", type=["pdf"])

with col_pdf:
    pdf_file = st.file_uploader("Choose the lecture-notes PDF", type=["pdf"])

syllabus_source_file = txt_file if syllabus_input_type == "TXT" else syllabus_pdf_file

if syllabus_source_file is not None and pdf_file is not None:

    st.success("✅ Files Uploaded Successfully")

    st.write("### File Details")

    col1, col2 = st.columns(2)

    with col1:
        st.write("**Syllabus:**", syllabus_source_file.name, f"({round(syllabus_source_file.size / 1024, 2)} KB)")

    with col2:
        st.write("**Lecture notes:**", pdf_file.name, f"({round(pdf_file.size / 1024, 2)} KB)")

    st.divider()

    if st.button("📖 Extract Syllabus"):
        # Build the skeleton (Step 1 only) as soon as the syllabus source is
        # available, so we know the unit names and can show hour-target
        # inputs for them. Works the same whether the syllabus came in as
        # TXT or PDF -- both paths produce the identical skeleton shape.
        try:
            if syllabus_input_type == "TXT":
                txt_bytes = txt_file.getvalue()
                syllabus_text = txt_bytes.decode("utf-8")
                syllabus = generate_syllabus_json(syllabus_text)
            else:
                syllabus = generate_syllabus_json_from_pdf(syllabus_pdf_file)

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
        st.header("📋 Topics & Hours")

        # Build one flat table across all units: Unit | Topic | Lecture Hours
        rows = []
        for unit_name, unit_data in completed.items():
            subtopics = unit_data.get("Subtopics", []) if isinstance(unit_data, dict) else []
            for sub in subtopics:
                if isinstance(sub, str):
                    # Defensive fallback: an older/unexpected skeleton shape
                    # where the subtopic never got wrapped into an object.
                    topic_name, hours = sub, ""
                else:
                    topic_name = sub.get("name") or sub.get("Topic") or sub.get("topic") or ""
                    hours = sub.get("lecture_hours", "")
                rows.append({"Unit": unit_name, "Topic": topic_name, "Lecture Hours": hours})

        topic_hours_df = pd.DataFrame(rows, columns=["Unit", "Topic", "Lecture Hours"])

        col_a, col_b = st.columns([2, 1])

        with col_a:
            st.subheader("Topic-by-topic hours")
            st.dataframe(
                topic_hours_df,
                use_container_width=True,
                hide_index=True
            )

        with col_b:
            unit_totals_df = (
                topic_hours_df.groupby("Unit", sort=False)["Lecture Hours"]
                .sum()
                .reset_index()
                .rename(columns={"Lecture Hours": "Total Hours"})
            )

            # Attach each unit's cap so over/under is visible at a glance.
            unit_totals_df["Cap"] = unit_totals_df["Unit"].map(
                lambda u: st.session_state.get(f"limit_{u}")
            )

            st.subheader("Total hours per unit")
            st.dataframe(
                unit_totals_df,
                use_container_width=True,
                hide_index=True
            )
            st.markdown(f"**Grand total: {topic_hours_df['Lecture Hours'].sum():g} hrs**")

        st.divider()

        # ------------------------------------
        # Class-by-class schedule (1 class = 1 hr)
        # ------------------------------------

        st.header("🗓️ Class-by-Class Schedule")
        st.caption(
            "Each row is one 1-hour class. A topic appears in every "
            "class its hours spill into — e.g. a 1.2 hr topic shows "
            "up in two consecutive classes."
        )

        class_schedule_df = build_class_schedule(topic_hours_df)

        if class_schedule_df.empty:
            st.info("No hours to schedule yet.")
        else:
            st.dataframe(
                class_schedule_df,
                use_container_width=True,
                hide_index=True
            )

            schedule_csv = class_schedule_df.to_csv(index=False)
            st.download_button(
                label="⬇️ Download Class Schedule (CSV)",
                data=schedule_csv,
                file_name="class_schedule.csv",
                mime="text/csv"
            )