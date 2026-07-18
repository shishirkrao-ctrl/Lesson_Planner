import json

def extract_topics(topic_line):

    topics = [x.strip() for x in topic_line.split(",")]

    topics = [x for x in topics if x]

    return topics

def split_into_topics(text):
    """
    Splits the syllabus into Topic -> Subtopics.
    Assumes every odd line is a topic
    and every even line contains its subtopics.
    """

    lines = [line.strip() for line in text.split("\n") if line.strip()]

    topics_dict = {}

    i = 0

    while i < len(lines) - 1:

        unit = lines[i]

        topics = lines[i + 1]

        topics_dict[unit] = topics

        i += 2

    return topics_dict

# preprocess.py

import re

def clean_text(text):
    """
    Cleans the syllabus text by:
    - Removing extra spaces
    - Removing tabs
    - Removing multiple blank lines
    - Removing unwanted bullets
    """

    # Replace tabs with spaces
    text = text.replace("\t", " ")

    # Remove bullets if present
    text = text.replace("•", "")
    text = text.replace("-", "")

    # Remove extra spaces
    text = re.sub(r' +', ' ', text)

    # Remove multiple blank lines
    text = re.sub(r'\n\s*\n+', '\n\n', text)

    return text.strip()

def generate_syllabus_json(syllabus_text: str) -> dict:
    """
    Runs Step 1 only (clean -> split -> extract) on raw syllabus text and
    returns the skeleton dict in memory (no file I/O). Fields like
    'lecture_hours' / 'difficulty' are still null at this point -- this is
    the shape json_filler.py's process_syllabus() expects as input.
    """
    cleaned = clean_text(syllabus_text)
    topic_dict = split_into_topics(cleaned)

    final_output = {}
    for unit, topics in topic_dict.items():
        # Use the same {"name", "difficulty", "lecture_hours"} dict shape
        # that PD_Extractor.py produces for the PDF path. If this stays a
        # flat list of strings, Gemini has no defined key to fill values
        # onto and ends up inventing its own field name per run (e.g.
        # "topic", "title", "Subtopic") -- Main.py only looks for a fixed
        # set of keys, so topics under any other key silently disappear
        # from the Topic/Hours table and the Class Schedule.
        final_output[unit] = {
            "Subtopics": [
                {"name": name, "difficulty": None, "lecture_hours": None}
                for name in extract_topics(topics)
            ]
        }

    return final_output