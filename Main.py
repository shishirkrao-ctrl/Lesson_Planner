import math
import streamlit as st
import pandas as pd
import tempfile
import os
import json

from google import genai
from google.genai import types

from Extractor import generate_syllabus_json


# ----------------------------------------------------
# GEMINI CLIENT
# ----------------------------------------------------

client = genai.Client()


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
# Helper: normalize a unit name for robust matching
# (Gemini can return names with different spacing/case
# than the original skeleton; without this, a unit can
# silently fail to match and skip hour-capping entirely.)
# ----------------------------------------------------

def _norm(name: str) -> str:
    return " ".join(str(name).strip().lower().split())


# ----------------------------------------------------
# Helper: round a list of values to 1 decimal place so that
# they sum EXACTLY to a given target (largest-remainder method)
# ----------------------------------------------------

def _round_preserving_sum(values: list[float], target_total: float, decimals: int = 1) -> list[float]:
    """
    Rounds each value in `values` to `decimals` places such that the sum of
    the rounded values equals `target_total` exactly (assuming target_total
    itself is representable at that precision).

    Plain independent rounding (e.g. round(x, 1) on each element) can drift
    away from the target because rounding errors accumulate. This uses the
    largest-remainder method: truncate everything down, then hand out the
    leftover smallest units to whichever values were truncated the most.

    Handles BOTH directions of drift:
      - remainder > 0  -> distribute leftover units upward (as before)
      - remainder < 0  -> claw back units so the sum never exceeds target
        (the old code clamped negative remainder to 0, which could let
        the total creep ABOVE target_total; that's fixed here)
    """
    if not values:
        return []

    unit = 10 ** decimals
    target_units = round(target_total * unit)

    # Work in integer "units" (e.g. tenths) to avoid float drift.
    scaled = [v * unit for v in values]
    floor_units = [math.floor(v) for v in scaled]
    remainder = target_units - sum(floor_units)

    if remainder > 0:
        # Distribute the remaining units to the entries with the largest
        # fractional remainder first, so the total lands exactly on target.
        order = sorted(
            range(len(scaled)),
            key=lambda i: scaled[i] - floor_units[i],
            reverse=True,
        )
        remainder = min(remainder, len(values))
        for i in range(remainder):
            floor_units[order[i]] += 1

    elif remainder < 0:
        # Floored values already sum to MORE than target (can happen with
        # float imprecision) -> take units away from the entries with the
        # SMALLEST fractional remainder first, so we never exceed target.
        order = sorted(
            range(len(scaled)),
            key=lambda i: scaled[i] - floor_units[i],
        )
        deficit = min(-remainder, len(values))
        for i in range(deficit):
            floor_units[order[i]] = max(0, floor_units[order[i]] - 1)

    return [units / unit for units in floor_units]


# ----------------------------------------------------
# Step 1: Skeleton -> Gemini fill-in -> hour scaling
# (inlined from json_filler.py, no import)
# ----------------------------------------------------

def process_syllabus(skeleton_json: dict, pdf_path: str, unit_limits: dict) -> dict:
    """
    Core pipeline:
      1. Uploads the PDF to Gemini.
      2. Asks Gemini ONLY to fill in 'difficulty' and 'lecture_hours' for the
         topics/subtopics that already exist in the skeleton, using the PDF
         as the source of truth. Gemini must not add/remove/rename topics,
         and the hours it returns are treated as RAW RELATIVE WEIGHTS only
         -- Gemini is explicitly told not to worry about hitting any total.
      3. Programmatically rescales each unit's subtopic hours so they sum to
         that unit's target from `unit_limits`, and HARD-CAPS the result so
         the sum can never exceed the target (only meet or come under it,
         then any float/rounding overshoot is trimmed away in code).

    Returns the completed dict.
    """
    print(f"Uploading {pdf_path} to Gemini...")
    uploaded_pdf = client.files.upload(file=pdf_path)

    prompt = f"""
    You are an expert academic curriculum engineer.

    TASK:
    Analyze the attached PDF Lecture Notes and use it ONLY to fill in the
    missing 'difficulty' and 'lecture_hours' fields for the topics and
    subtopics that ALREADY EXIST in the Input Skeleton JSON below.

    CRITICAL INSTRUCTIONS:
    1. Do NOT add, remove, rename, merge, split, or reorder any unit, topic,
       or subtopic. Every key and name in the skeleton must be reproduced
       exactly as given, character-for-character, including unit names.
    2. 'difficulty': integer from 1 (easiest) to 10 (hardest), based on the
       conceptual depth of that topic as covered in the PDF.
    3. 'lecture_hours': a RAW estimate in hours reflecting how much relative
       depth/length that topic is given in the PDF. These are RELATIVE
       WEIGHTS ONLY -- they will be rescaled programmatically afterward to
       fit fixed per-unit totals, so do NOT try to make them sum to any
       particular number yourself. Just estimate proportionally.
    4. Base every value strictly on the PDF content. If a topic is not
       covered in the PDF, make a conservative estimate rather than
       inventing detail.
    5. Output ONLY a valid JSON object matching the exact structure of the
       skeleton below, with all nulls filled in. No commentary, no markdown
       code fences, no extra keys.

    --- START INPUT SKELETON JSON ---
    {json.dumps(skeleton_json, indent=2)}
    --- END INPUT SKELETON JSON ---
    """

    print("Sending payload to Gemini...")

    # Pass the prompt AND the uploaded PDF to the model
    response = client.models.generate_content(
        model='gemini-3.5-flash',
        contents=[prompt, uploaded_pdf],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.2,
        ),
    )
    print(response.text)
    # Parse the LLM's JSON response
    syllabus_data = json.loads(response.text)

    # ---------------------------------------------------------
    # Step 2: Scale + hard-cap lecture hours per unit
    # ---------------------------------------------------------
    print("Scaling lecture hours to fit unit limits (hard cap, never exceeded)...")

    # Normalize unit_limits keys once so a stray space/case difference
    # coming back from Gemini can't cause a unit to silently skip capping.
    normalized_limits = {_norm(k): (k, v) for k, v in unit_limits.items()}

    for unit_name, unit_data in syllabus_data.items():
        match = normalized_limits.get(_norm(unit_name))
        if match is None:
            print(
                f"⚠️ WARNING: unit '{unit_name}' returned by Gemini has no "
                f"matching entry in unit_limits -- its hours were NOT capped."
            )
            continue

        _, target_hours = match
        subtopics = unit_data.get("Subtopics", [])

        if not subtopics:
            continue

        current_sum = sum(float(sub.get("lecture_hours", 0)) for sub in subtopics)

        if current_sum > 0:
            # Scale each subtopic proportionally to its raw weight so the
            # *unrounded* values already sum to target_hours...
            raw_scaled = [
                (float(sub.get("lecture_hours", 0)) / current_sum) * target_hours
                for sub in subtopics
            ]
        else:
            # No usable weights from Gemini (all zero/missing) -> split evenly
            # instead of leaving stale/zero values that won't hit the target.
            raw_scaled = [target_hours / len(subtopics)] * len(subtopics)

        # ...then round to 1 decimal place WITHOUT exceeding the target.
        rounded = _round_preserving_sum(raw_scaled, target_hours, decimals=1)

        for sub, hours in zip(subtopics, rounded):
            sub["lecture_hours"] = hours

        # ---------------------------------------------------------
        # Hard verification: guarantee the unit total never exceeds
        # its cap, even after all the above. This is the final
        # safety net in case of any residual float weirdness.
        # ---------------------------------------------------------
        final_sum = round(sum(sub["lecture_hours"] for sub in subtopics), 1)

        if final_sum > target_hours:
            excess = round(final_sum - target_hours, 1)
            print(
                f"⚠️ WARNING: '{unit_name}' totaled {final_sum} hrs, "
                f"exceeding its {target_hours} hr cap by {excess} hrs -- trimming."
            )
            # Repeatedly shave 0.1h off the currently-largest subtopic
            # until we're back at or under the cap.
            guard = 0
            max_iterations = int(excess / 0.1) + len(subtopics) + 10
            while excess > 0 and guard < max_iterations:
                guard += 1
                largest = max(subtopics, key=lambda s: s["lecture_hours"])
                if largest["lecture_hours"] <= 0:
                    break  # nothing left to trim
                take = min(0.1, largest["lecture_hours"], excess)
                largest["lecture_hours"] = round(largest["lecture_hours"] - take, 1)
                excess = round(excess - take, 1)
        elif final_sum < target_hours:
            print(
                f"ℹ️ '{unit_name}' totals {final_sum} hrs "
                f"(cap {target_hours} hrs) -- within limit."
            )
        else:
            print(f"✅ '{unit_name}' totals exactly {final_sum} hrs (cap {target_hours} hrs).")

    return syllabus_data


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