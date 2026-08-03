"""
PD_Extractor.py

Step 1 of the PDF syllabus pipeline: turn a syllabus PDF into the same
unfilled topic skeleton shape that Extractor.generate_syllabus_json()
produces from a TXT file, i.e. {unit_name: {"Subtopics": [...]}}.

This used to guess unit headings from font size (pdfplumber), which broke
on syllabus PDFs that don't reliably make headings visually bigger than
body text (e.g. PES University's format, where "Unit 1: Introduction" is
just bold, not larger). Gemini reads the PDF directly instead, the same
way syllabus_processor.py already does for the notes-filling step.
"""
import json
import os
import tempfile

from google import genai
from google.genai import types

# ----------------------------------------------------
# GEMINI CLIENT (same client/model as syllabus_processor.py)
# ----------------------------------------------------

client = genai.Client()

_SKELETON_PROMPT = """
You are an expert academic-curriculum parser.

TASK:
Read the attached course syllabus PDF and extract ONLY its unit-by-unit
syllabus content -- the section usually titled "Course Contents" /
"Syllabus Contents" that lists each unit (e.g. "Unit 1: Introduction",
"Module 2: ...") together with the topics/subtopics taught in that unit.

Extract ONLY that section. Do NOT extract or include anything from the
course objectives, course outcomes, laboratory experiment list, textbooks/
references, evaluation scheme, credit structure, or any other part of the
document.

OUTPUT FORMAT:
Return ONLY a valid JSON object shaped exactly like this -- no commentary,
no markdown code fences, no extra keys:

{
  "<unit heading, exactly as printed, e.g. 'Unit 1: Introduction'>": {
    "Subtopics": ["<topic 1>", "<topic 2>", "..."]
  },
  "<next unit heading>": {
    "Subtopics": ["..."]
  }
}

RULES:
1. Use each unit's heading text exactly as printed (keep the "Unit N:" /
   "Module N:" prefix if the PDF has one).
2. Split each unit's body into individual topics/subtopics the way the
   syllabus itself separates them (usually commas). Each entry should be a
   short topic phrase, not a full sentence -- do not merge several distinct
   topics into one string, and do not split a single topic across two
   entries.
3. Do NOT include hour counts (e.g. "14 Hours", "14 hours") as a topic.
4. Preserve the original order of units and of topics within each unit.
5. If the PDF has no identifiable unit/topic structure, return {}.
"""


def _read_bytes(pdf_file) -> bytes:
    """Accepts a Streamlit UploadedFile, any file-like object, a path, or raw bytes."""
    if hasattr(pdf_file, "getvalue"):
        return pdf_file.getvalue()
    if hasattr(pdf_file, "read"):
        return pdf_file.read()
    if isinstance(pdf_file, (bytes, bytearray)):
        return bytes(pdf_file)
    with open(pdf_file, "rb") as f:
        return f.read()


def generate_syllabus_json_from_pdf(pdf_file) -> dict:
    """
    Uploads the syllabus PDF to Gemini and asks it to extract just the
    unit -> subtopics skeleton (course objectives/outcomes/textbooks/labs
    are deliberately excluded). Returns the same shape
    process_syllabus() / _normalize_skeleton() expect:
      {unit_name: {"Subtopics": [{"name":..., "difficulty": None, "lecture_hours": None}, ...]}}
    """
    data = _read_bytes(pdf_file)

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    try:
        uploaded_pdf = client.files.upload(file=tmp_path)
        response = client.models.generate_content(
            model="gemini-3.5-flash",
            contents=[_SKELETON_PROMPT, uploaded_pdf],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        raw_skeleton = json.loads(response.text)
    finally:
        os.remove(tmp_path)

    skeleton = {}
    for unit, unit_data in (raw_skeleton or {}).items():
        subtopics = unit_data.get("Subtopics", []) if isinstance(unit_data, dict) else []
        cleaned = [str(t).strip() for t in subtopics if str(t).strip()]
        if not cleaned:
            continue
        skeleton[unit] = {
            "Subtopics": [
                {"name": name, "difficulty": None, "lecture_hours": None}
                for name in cleaned
            ]
        }

    return skeleton
