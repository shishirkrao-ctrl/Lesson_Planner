"""
Packing units/topics into numbered classes and slotting in ISA windows +
buffer days. No Streamlit calls in this module — pure data shaping, used by
results.py's render_schedule().
"""
import math

import pandas as pd
from datetime import date


def compute_unit_class_blocks(topic_hours_df: pd.DataFrame, minutes_per_class: float = 60.0) -> list:
    """
    Packs each unit's topics on its OWN fresh minute timeline (unlike
    build_class_schedule, which runs one continuous timeline across all
    units) so every unit starts on a clean class boundary. Topics within a
    unit still blend across class boundaries as before.

    Returns an ordered list of {"unit", "n_classes", "class_topics"} where
    class_topics is a list of topic-strings, one per class, for that unit.
    Assumes topic_hours_df's rows are grouped by unit (contiguous), which is
    how build_hours_table produces it.
    """
    minutes_per_class = float(minutes_per_class) if minutes_per_class else 60.0
    if minutes_per_class <= 0:
        minutes_per_class = 60.0

    blocks = []
    current_unit = None
    current_rows = []

    def flush(unit_name, rows):
        local_time = 0.0
        intervals = []
        for row in rows:
            try:
                minutes = float(row["Lecture Minutes"])
            except (TypeError, ValueError):
                minutes = 0.0
            s = local_time
            e = local_time + minutes
            intervals.append((row["Topic"], s, e))
            local_time = e
        n_classes = math.ceil(round(local_time / minutes_per_class, 6)) if local_time > 0 else 0
        class_topics = []
        for j in range(1, n_classes + 1):
            cstart = (j - 1) * minutes_per_class
            cend = j * minutes_per_class
            topics = [t for (t, s, e) in intervals if s < cend and e > cstart]
            class_topics.append(", ".join(topics) if topics else "-")
        blocks.append({"unit": unit_name, "n_classes": n_classes, "class_topics": class_topics})

    for _, row in topic_hours_df.iterrows():
        if current_unit is None:
            current_unit, current_rows = row["Unit"], [row]
        elif row["Unit"] == current_unit:
            current_rows.append(row)
        else:
            flush(current_unit, current_rows)
            current_unit, current_rows = row["Unit"], [row]
    if current_unit is not None:
        flush(current_unit, current_rows)
    return blocks


def build_buffered_schedule(topic_hours_df: pd.DataFrame, minutes_per_class: float, checkpoints: list) -> tuple:
    """
    Lays units out class-by-class (see compute_unit_class_blocks), but no
    unit is ever allowed to straddle or start inside an ISA window: whichever
    unit doesn't fully fit before a checkpoint gets deferred — together with
    every unit after it — to start right after that ISA, and whatever gap is
    left over beforehand is filled with explicit Buffer rows.

    checkpoints: list of (idx, label, isa_start, isa_end) sorted by idx,
    where idx = number of real teaching classes before that ISA starts.

    Returns (display_df, total_classes_used).
    """
    blocks = compute_unit_class_blocks(topic_hours_df, minutes_per_class)

    events = []  # ("unit", block_index) | ("buffer", count) | ("isa", label, start, end)
    content_end = 0
    unit_i = 0

    for idx, label, s, e in checkpoints:
        while unit_i < len(blocks):
            candidate_end = content_end + blocks[unit_i]["n_classes"]
            if candidate_end <= idx:
                events.append(("unit", unit_i))
                content_end = candidate_end
                unit_i += 1
            else:
                break
        gap = idx - content_end
        if gap > 0:
            events.append(("buffer", gap))
            content_end = idx
        events.append(("isa", label, s, e))

    for j in range(unit_i, len(blocks)):
        events.append(("unit", j))
        content_end += blocks[j]["n_classes"]

    display_rows = []
    class_no = 0
    for ev in events:
        if ev[0] == "unit":
            block = blocks[ev[1]]
            for topics in block["class_topics"]:
                class_no += 1
                display_rows.append({"Class": class_no, "Topics": topics})
        elif ev[0] == "buffer":
            for _ in range(ev[1]):
                class_no += 1
                display_rows.append({"Class": class_no, "Topics": "Buffer — revision / catch-up"})
        else:  # isa marker — doesn't consume a class number
            _, label, s, e = ev
            display_rows.append({"Class": "ISA", "Topics": f"{label} week  \u00b7  {s} \u2192 {e}"})

    display_df = pd.DataFrame(display_rows, columns=["Class", "Topics"])
    display_df["Class"] = display_df["Class"].astype(str)
    return display_df, class_no


def isa_marker_class_index(teaching_dates: list, isa_start: date) -> int:
    """How many classes (teaching dates) fall strictly before isa_start.
    The ISA-week marker gets inserted right after that many classes."""
    if isa_start is None:
        return None
    return sum(1 for d in teaching_dates if d < isa_start)
