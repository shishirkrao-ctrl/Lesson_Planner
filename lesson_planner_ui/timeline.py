"""
Shared timeline-packing logic.

Both data_helpers.build_class_schedule() (one continuous timeline across
every unit) and schedule_builder.compute_unit_class_blocks() (a fresh
timeline per unit) need the same core operation: lay a sequence of topics
back-to-back on a minute timeline, then slice that timeline into
fixed-length "classes", with a topic appearing in every class its interval
overlaps. That core logic used to be duplicated in both places; it now
lives here as the single implementation both modules call into.

No Streamlit calls in this module — pure data shaping.
"""
import math


def pack_topics_into_classes(rows, minutes_per_class: float = 60.0) -> tuple:
    """
    Lays `rows` (each needing a "Topic" name and a "Lecture Minutes" value)
    back-to-back on a minute timeline starting at 0, then slices that
    timeline into classes of length `minutes_per_class`. A topic is
    included in every class whose interval it overlaps, so a topic that
    spills over a class boundary shows up in every class it touches.

    Returns (class_topics, n_classes) where class_topics is a list of
    comma-joined topic strings, one per class (or "-" for an empty class).
    """
    minutes_per_class = float(minutes_per_class) if minutes_per_class else 60.0
    if minutes_per_class <= 0:
        minutes_per_class = 60.0

    intervals = []
    current_time = 0.0
    for row in rows:
        try:
            minutes = float(row["Lecture Minutes"])
        except (TypeError, ValueError):
            minutes = 0.0
        start = current_time
        end = current_time + minutes
        intervals.append((row["Topic"], start, end))
        current_time = end

    n_classes = math.ceil(round(current_time / minutes_per_class, 6)) if current_time > 0 else 0

    class_topics = []
    for class_num in range(1, n_classes + 1):
        class_start = (class_num - 1) * minutes_per_class
        class_end = class_num * minutes_per_class
        topics = [t for (t, s, e) in intervals if s < class_end and e > class_start]
        class_topics.append(", ".join(topics) if topics else "-")

    return class_topics, n_classes
