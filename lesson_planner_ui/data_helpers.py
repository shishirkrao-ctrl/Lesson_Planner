"""
Turning the backend's syllabus JSON into the DataFrames the UI renders:
sections (unit -> topics), an hours table, and a flat class-by-class
schedule. No Streamlit calls in this module — pure data shaping.
"""
import math

import pandas as pd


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
            raw_hours = t["hours"] if t["hours"] is not None else 0
            rows.append(
                {
                    "Unit": section["heading"],
                    "Topic": t["name"],
                    "Lecture Hours": raw_hours,
                    "Lecture Minutes": raw_hours * 60,
                    "Difficulty": t["difficulty"] if t["difficulty"] is not None else "",
                }
            )
    topic_df = pd.DataFrame(
        rows, columns=["Unit", "Topic", "Lecture Hours", "Lecture Minutes", "Difficulty"]
    )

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


def build_class_schedule(topic_hours_df: pd.DataFrame, minutes_per_class: float = 60.0) -> pd.DataFrame:
    """
    Lays every topic out on a single minute timeline back-to-back, in the
    order they appear in topic_hours_df, then slices that timeline into
    "classes" of length `minutes_per_class`. A topic is listed in a class
    whenever its [start, end) interval overlaps that class's interval, so a
    topic that spills over a class boundary shows up in every class it
    touches.
    """
    minutes_per_class = float(minutes_per_class) if minutes_per_class else 60.0
    if minutes_per_class <= 0:
        minutes_per_class = 60.0

    intervals = []
    current_time = 0.0

    for _, row in topic_hours_df.iterrows():
        try:
            minutes = float(row["Lecture Minutes"])
        except (TypeError, ValueError):
            minutes = 0.0
        start = current_time
        end = current_time + minutes
        intervals.append({"Unit": row["Unit"], "Topic": row["Topic"], "start": start, "end": end})
        current_time = end

    total_classes = math.ceil(round(current_time / minutes_per_class, 6)) if current_time > 0 else 0

    class_rows = []
    for class_num in range(1, total_classes + 1):
        class_start = (class_num - 1) * minutes_per_class
        class_end = class_num * minutes_per_class
        topics_in_class = [
            iv["Topic"] for iv in intervals if iv["start"] < class_end and iv["end"] > class_start
        ]
        class_rows.append(
            {"Class": class_num, "Topics": ", ".join(topics_in_class) if topics_in_class else "-"}
        )

    return pd.DataFrame(class_rows, columns=["Class", "Topics"])
