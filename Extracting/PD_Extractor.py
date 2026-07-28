"""
PD_Extractor.py

Step 1 of the PDF syllabus pipeline: turn a syllabus PDF into the same
unfilled topic skeleton shape that Extractor.generate_syllabus_json()
produces from a TXT file, i.e. {unit_name: {"Subtopics": [...]}}.
"""
import re

import pdfplumber

# ----------------------------------------------------
# HELPER: Extract text lines along with their font size
# ----------------------------------------------------

def extract_lines_with_size(pdf_file) -> list:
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
# ----------------------------------------------------

def build_sections(lines: list, heading_size_threshold: float = 12) -> list:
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
# Entry point: PDF -> unfilled topic skeleton
# ----------------------------------------------------

def generate_syllabus_json_from_pdf(pdf_file) -> dict:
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