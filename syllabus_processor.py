"""
syllabus_processor.py

Core (non-UI) logic for the Syllabus Hours Extractor:
  - Uploading one or more PDFs + skeleton JSON to Gemini to fill in
    difficulty/lecture_hours
  - Scaling and hard-capping each unit's lecture hours to a target total

Kept separate from streamlit_app.py so the processing logic can be tested,
reused, or swapped out without touching any UI code.
"""

import math
import json

from google import genai
from google.genai import types


# ----------------------------------------------------
# GEMINI CLIENT
# ----------------------------------------------------

client = genai.Client()


# ----------------------------------------------------
# Helper: normalize a unit name for robust matching
# (Gemini can return names with different spacing/case
# than the original skeleton; without this, a unit can
# silently fail to match and skip hour-capping entirely.)
# ----------------------------------------------------

def _norm(name: str) -> str:
    return " ".join(str(name).strip().lower().split())


# ----------------------------------------------------
# Helper: pull a value out of a dict trying several possible
# key spellings, since Gemini isn't 100% reliable about which
# key name it uses for a given field.
# ----------------------------------------------------

def _get_any(d: dict, keys: list):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


_NAME_KEYS = ["name", "Name", "topic", "Topic", "title", "Title", "subtopic", "Subtopic"]
_DIFF_KEYS = ["difficulty", "Difficulty"]
_HOURS_KEYS = ["lecture_hours", "Lecture_Hours", "lectureHours", "hours", "Hours"]
_SUBTOPIC_LIST_KEYS = ["Subtopics", "subtopics", "Subtopic", "topics", "Topics"]


# ----------------------------------------------------
# Helper: turn Gemini's raw JSON response into something we can
# safely look values up from, WITHOUT trusting its structure to
# match our skeleton exactly.
#
# Returns:
#   exact_lookup: (norm_unit, norm_topic_name) -> {"difficulty", "lecture_hours"}
#   unit_lists:   norm_unit -> ordered list of {"difficulty", "lecture_hours"}
#                 (used as a positional fallback if name-matching misses but
#                 the topic counts line up, e.g. Gemini reworded a topic
#                 slightly but kept it in the same position)
# ----------------------------------------------------

def _flatten_gemini_response(gemini_data: dict):
    exact_lookup = {}
    unit_lists = {}

    if not isinstance(gemini_data, dict):
        return exact_lookup, unit_lists

    for unit_name, unit_data in gemini_data.items():
        norm_unit = _norm(unit_name)

        subtopics = None
        if isinstance(unit_data, dict):
            subtopics = _get_any(unit_data, _SUBTOPIC_LIST_KEYS)
        elif isinstance(unit_data, list):
            subtopics = unit_data

        if not isinstance(subtopics, list):
            continue

        ordered = []
        for entry in subtopics:
            if not isinstance(entry, dict):
                # A bare string has no difficulty/hours to recover.
                ordered.append({"difficulty": None, "lecture_hours": None})
                continue

            topic_name = _get_any(entry, _NAME_KEYS)
            values = {
                "difficulty": _get_any(entry, _DIFF_KEYS),
                "lecture_hours": _get_any(entry, _HOURS_KEYS),
            }
            ordered.append(values)

            if topic_name:
                exact_lookup[(norm_unit, _norm(topic_name))] = values

        unit_lists[norm_unit] = ordered

    return exact_lookup, unit_lists


# ----------------------------------------------------
# Helper: rebuild the syllabus dict FROM THE ORIGINAL SKELETON,
# only pulling 'difficulty'/'lecture_hours' out of Gemini's response.
#
# This guarantees the output always has exactly the units/topics/
# key-names our own code produced -- Gemini's response is treated
# purely as a data source to look values up in, not as the object
# we build the rest of the pipeline on top of. Any topic Gemini's
# response can't be matched to is logged explicitly and defaults
# to 0 hours, instead of silently disappearing several steps later
# in a CSV column.
# ----------------------------------------------------

def _rebuild_from_skeleton(skeleton_json: dict, gemini_data: dict) -> dict:
    exact_lookup, unit_lists = _flatten_gemini_response(gemini_data)

    result = {}
    unmatched = []

    for unit_name, unit_data in skeleton_json.items():
        norm_unit = _norm(unit_name)
        subtopics_in = unit_data.get("Subtopics", []) if isinstance(unit_data, dict) else []
        positional = unit_lists.get(norm_unit, [])
        use_positional_fallback = len(positional) == len(subtopics_in)

        new_subtopics = []
        for i, sub in enumerate(subtopics_in):
            if isinstance(sub, dict):
                topic_name = _get_any(sub, _NAME_KEYS) or ""
            elif isinstance(sub, str):
                topic_name = sub
            else:
                topic_name = ""

            if not topic_name:
                continue

            match = exact_lookup.get((norm_unit, _norm(topic_name)))

            if match is None and use_positional_fallback:
                match = positional[i]

            if match is None or match.get("lecture_hours") is None:
                unmatched.append(f"{unit_name} -> {topic_name}")
                difficulty = match.get("difficulty") if match else None
                hours = 0.0
            else:
                difficulty = match.get("difficulty")
                try:
                    hours = float(match.get("lecture_hours"))
                except (TypeError, ValueError):
                    hours = 0.0

            new_subtopics.append({
                "name": topic_name,
                "difficulty": difficulty,
                "lecture_hours": hours,
            })

        result[unit_name] = {"Subtopics": new_subtopics}

    if unmatched:
        print(
            "⚠️ WARNING: could not match Gemini's response to these topics -- "
            "they defaulted to 0 lecture hours:"
        )
        for u in unmatched:
            print(f"   - {u}")

    return result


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
        (clamping negative remainder to 0 would let the total creep ABOVE
        target_total, so it's handled explicitly here instead)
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
# Step 1 + 2: Skeleton -> Gemini fill-in -> hour scaling/capping
# ----------------------------------------------------

def process_syllabus(skeleton_json: dict, pdf_paths, unit_limits: dict) -> dict:
    """
    Core pipeline:
      1. Uploads ALL lecture-notes PDFs to Gemini (a syllabus's material is
         often split across multiple files -- e.g. one per unit, or one per
         week -- so every file is attached to the same request).
      2. Asks Gemini ONLY to fill in 'difficulty' and 'lecture_hours' for the
         topics/subtopics that already exist in the skeleton, using the
         PDFs together as the source of truth. Gemini must not add/remove/
         rename topics, and the hours it returns are treated as RAW RELATIVE
         WEIGHTS only -- Gemini is explicitly told not to worry about
         hitting any total.
      3. Programmatically rescales each unit's subtopic hours so they sum to
         that unit's target from `unit_limits`, and HARD-CAPS the result so
         the sum can never exceed the target (only meet or come under it,
         then any float/rounding overshoot is trimmed away in code).

    Args:
        skeleton_json: the unit/topic skeleton to fill in.
        pdf_paths: path (str) to a single PDF, OR a list of paths to
            multiple PDFs. All are uploaded and passed to Gemini together.
        unit_limits: dict of unit name -> target lecture hours.

    Returns the completed dict.
    """
    # Accept either a single path (backwards compatible) or a list of paths.
    if isinstance(pdf_paths, str):
        pdf_paths = [pdf_paths]

    if not pdf_paths:
        raise ValueError("process_syllabus requires at least one PDF path.")

    uploaded_pdfs = []
    for path in pdf_paths:
        print(f"Uploading {path} to Gemini...")
        uploaded_pdfs.append(client.files.upload(file=path))

    num_files = len(uploaded_pdfs)
    files_note = (
        "a single PDF of Lecture Notes"
        if num_files == 1
        else f"{num_files} PDFs of Lecture Notes (attached together, "
             f"covering the same course -- e.g. split by unit/week/module)"
    )

    prompt = f"""
    You are an expert academic curriculum engineer.

    TASK:
    Analyze the attached {files_note} and use them ONLY to fill in the
    missing 'difficulty' and 'lecture_hours' fields for the topics and
    subtopics that ALREADY EXIST in the Input Skeleton JSON below.

    CRITICAL INSTRUCTIONS:
    1. Do NOT add, remove, rename, merge, split, or reorder any unit, topic,
       or subtopic. Every key and name in the skeleton must be reproduced
       exactly as given, character-for-character, including unit names.
    2. Treat all attached PDFs as ONE combined source of truth for the
       course. A single topic's coverage may be spread across more than one
       file (e.g. an intro in one file and worked examples in another) --
       in that case, combine the relevant content from every file that
       discusses it before estimating difficulty/hours for that topic.
    3. 'difficulty': integer from 1 (easiest) to 10 (hardest), based on the
       conceptual depth of that topic as covered across the PDFs.
    4. 'lecture_hours': a RAW estimate in hours reflecting how much relative
       depth/length that topic is given across the PDFs. These are RELATIVE
       WEIGHTS ONLY -- they will be rescaled programmatically afterward to
       fit fixed per-unit totals, so do NOT try to make them sum to any
       particular number yourself. Just estimate proportionally.
    5. Base every value strictly on the PDF content. If a topic is not
       covered in any of the PDFs, make a conservative estimate rather than
       inventing detail.
    6. Output ONLY a valid JSON object matching the exact structure of the
       skeleton below, with all nulls filled in. No commentary, no markdown
       code fences, no extra keys.

    --- START INPUT SKELETON JSON ---
    {json.dumps(skeleton_json, indent=2)}
    --- END INPUT SKELETON JSON ---
    """

    print(f"Sending payload ({num_files} PDF(s)) to Gemini...")

    # Pass the prompt AND all uploaded PDFs to the model
    response = client.models.generate_content(
        model='gemini-3.5-flash',
        contents=[prompt, *uploaded_pdfs],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.2,
        ),
    )
    # Parse the LLM's JSON response. IMPORTANT: we do NOT use this as our
    # working data structure directly -- Gemini can drift on key names,
    # topic wording, etc. Instead we treat it purely as a source to pull
    # 'difficulty'/'lecture_hours' values from, and rebuild the syllabus
    # from our own skeleton so the output shape is always guaranteed.
    gemini_data = json.loads(response.text)
    syllabus_data = _rebuild_from_skeleton(skeleton_json, gemini_data)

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