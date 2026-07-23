import json
import os
import re
import datetime
from functools import wraps
from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from sentence_transformers import SentenceTransformer
from google import genai
from dotenv import load_dotenv
import chromadb

# ── Bootstrap ────────────────────────────────────────────────────────────────
load_dotenv()
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.environ["HF_HOME"]    = os.path.join(BASE_DIR, ".model_cache")
os.environ["TORCH_HOME"] = os.path.join(BASE_DIR, ".model_cache")

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or os.urandom(32).hex()

# ── Gemini client ─────────────────────────────────────────────────────────────
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
gemini_client  = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# ── User DB ───────────────────────────────────────────────────────────────────
USER_DB = os.path.join(BASE_DIR, "users.json")

def load_users():
    """Return users dict keyed by username. Each value: {email, password}."""
    if not os.path.exists(USER_DB):
        default = {
            "student": {"email": "student@hu.edu.pk", "password": "hu2026"},
            "admin":   {"email": "admin@hu.edu.pk",   "password": "admin123"},
        }
        with open(USER_DB, "w") as f:
            json.dump(default, f, indent=4)
        return default
    try:
        with open(USER_DB) as f:
            data = json.load(f)
        # ── Migrate old flat format  {"username": "password"} on the fly ──
        migrated = False
        for k, v in list(data.items()):
            if isinstance(v, str):
                data[k] = {"email": f"{k.lower().replace(' ', '.')}@hu.edu.pk", "password": v}
                migrated = True
        if migrated:
            with open(USER_DB, "w") as f:
                json.dump(data, f, indent=4)
        return data
    except Exception:
        return {}

def _email_taken(email: str, users: dict) -> bool:
    email = email.lower().strip()
    return any(v.get("email", "").lower() == email for v in users.values())

def save_user(username: str, email: str, password: str):
    """
    Returns (True, None) on success.
    Returns (False, reason) where reason is 'username' | 'email' on conflict.
    """
    users = load_users()
    if username in users:
        return False, "username"
    if _email_taken(email, users):
        return False, "email"
    users[username] = {"email": email.lower().strip(), "password": password}
    with open(USER_DB, "w") as f:
        json.dump(users, f, indent=4)
    return True, None

# ── Knowledge Base ────────────────────────────────────────────────────────────
DATA_FILES = [
    "prerequisites and courses data.json",
    "Exam and academic rules.json",
    "timetable_and_sections.json",
    "hostel_rules.json",
    "internship_rules.json",
    "transport_rules.json",
    "offered_courses_spring2026.json",
]

def load_documents():
    docs = []
    for fname in DATA_FILES:
        path = os.path.join(BASE_DIR, fname)
        try:
            with open(path, encoding="utf-8") as f:
                docs.extend(json.load(f))
        except FileNotFoundError:
            pass
    return docs

# ── Embedding model (loaded once at startup) ──────────────────────────────────
print("Loading embedding model…")
embed_model = SentenceTransformer("all-MiniLM-L6-v2")
print("Embedding model ready.")

# ── ChromaDB ──────────────────────────────────────────────────────────────────
def build_vector_db():
    documents = load_documents()
    db  = chromadb.PersistentClient(path=os.path.join(BASE_DIR, "chroma_db"))
    col = db.get_or_create_collection("university_data")
    existing_count = col.count()
    uniq = {d["id"]: d for d in documents}
    expected = len(uniq)
    if existing_count < expected:
        # Rebuild if stale or empty
        if existing_count > 0:
            db.delete_collection("university_data")
            col = db.get_or_create_collection("university_data")
        txts = [d["content"] for d in uniq.values()]
        ids  = list(uniq.keys())
        embs = embed_model.encode(txts, batch_size=32, show_progress_bar=False).tolist()
        col.add(documents=txts, ids=ids, embeddings=embs)
        print(f"ChromaDB: indexed {len(ids)} documents.")
    else:
        print(f"ChromaDB: {col.count()} documents already indexed.")
    return col

print("Building vector DB…")
collection = build_vector_db()
print("Vector DB ready.")

# ── Intent classification ────────────────────────────────────────────────────
# A single source of truth for "what kind of question is this", used by both
# search() (to fetch the right documents) and generate_answer() (to build the
# right prompt). Keeping this in one place is what stops study-scheme and
# timetable answers from bleeding into each other.
SCHEME_KEYWORDS = ["study scheme", "course scheme", "all semester", "all 8 semester",
                   "8 semester", "full scheme", "complete scheme", "full curriculum",
                   "all courses", "entire curriculum", "whole curriculum", "program scheme",
                   "degree scheme", "curriculum scheme"]
TIMETABLE_KEYWORDS = ["timetable", "time table", "schedule", "class time", "when is",
                      "when does", "which room", "which day", "what time", "faculty for",
                      "who teaches", "section a", "section b"]
OFFERED_KEYWORDS = ["what courses are", "which courses are", "courses offered",
                    "courses being offered", "courses running", "currently offered",
                    "offered right now", "offered this semester", "offered in sem",
                    "offered in semester", "courses in sem", "running right now",
                    "what is offered", "what subjects are", "subjects offered",
                    "courses available", "available courses"]

def classify_intent(q_lower: str) -> str:
    """Returns one of: 'scheme', 'timetable', 'offered_courses', 'general'.

    Order matters: a query mentioning both "scheme" and "schedule"-ish words is
    rare, but if it happens we prefer 'scheme' since that's the more specific,
    deliberate ask (a full curriculum listing) versus the generic word "schedule".
    """
    is_scheme = any(kw in q_lower for kw in SCHEME_KEYWORDS)
    if is_scheme:
        return "scheme"
    is_offered = any(kw in q_lower for kw in OFFERED_KEYWORDS)
    if is_offered:
        return "offered_courses"
    is_timetable = any(kw in q_lower for kw in TIMETABLE_KEYWORDS)
    if is_timetable:
        return "timetable"
    return "general"

# ── Search ────────────────────────────────────────────────────────────────────
def search(query, n=10):
    if collection.count() == 0:
        return [], "general"
    emb = embed_model.encode([query]).tolist()
    q_lower = query.lower()
    intent = classify_intent(q_lower)

    if intent == "scheme":
        # Determine target program from the query. There is a complete,
        # consistently-named set of HEC_{PROGRAM}_SEM{1..8}_OVERVIEW /
        # HEC_{PROGRAM}_SEM{N}_HU_SPRING26 documents for every program (BSCS,
        # BSSE, BSAI) covering all 8 semesters — these are the authoritative
        # source for "study scheme" answers and must always be fetched
        # directly by id rather than relying on similarity search, which can
        # easily under-rank a handful of summary docs against 100+ granular
        # per-course docs.
        if any(k in q_lower for k in ["bsai", "artificial intelligence"]):
            prog_code, prog_name = "BSAI", "Artificial Intelligence"
        elif any(k in q_lower for k in ["bsse", "software engineering"]):
            prog_code, prog_name = "BSSE", "Software Engineering"
        elif any(k in q_lower for k in ["bscs", "computer science"]):
            prog_code, prog_name = "BSCS", "Computer Science"
        else:
            prog_code, prog_name = None, None

        if prog_code:
            all_docs = collection.get(where=None)
            docs_by_id = dict(zip(all_docs.get("ids", []), all_docs.get("documents", [])))
            scheme_docs = []
            for n in range(1, 9):
                for key in (f"HEC_{prog_code}_SEM{n}_OVERVIEW", f"HEC_{prog_code}_SEM{n}_HU_SPRING26"):
                    if key in docs_by_id:
                        scheme_docs.append(docs_by_id[key])
                        break
            # Supplementary policy docs (duration, credit hours) always useful
            # for a "study scheme" answer.
            for key in ("HEC_BS_PROGRAM_DURATION_POLICY", "HEC_CREDIT_HOUR_ENROLLMENT_POLICY"):
                if key in docs_by_id:
                    scheme_docs.append(docs_by_id[key])
            if scheme_docs:
                return scheme_docs, intent
            # Fall through to semantic search below if, for some reason, none
            # of the expected overview docs exist for this program.


    if intent == "offered_courses":
        # Fetch the specific offered-courses document(s) for this program + semester
        all_docs = collection.get(where=None)
        docs_by_id = dict(zip(all_docs.get("ids", []), all_docs.get("documents", [])))

        # Determine program
        if any(k in q_lower for k in ["bsai", "artificial intelligence"]):
            prog_code = "BSAI"
        elif any(k in q_lower for k in ["bsse", "software engineering"]):
            prog_code = "BSSE"
        elif any(k in q_lower for k in ["bscs", "computer science"]):
            prog_code = "BSCS"
        else:
            prog_code = None

        # Determine semester number
        sem_num = None
        sem_match = re.search(r'\bsem(?:ester)?\s*(\d)\b', q_lower)
        if sem_match:
            sem_num = int(sem_match.group(1))

        result_docs = []
        if prog_code and sem_num:
            key = f"OFFERED_{prog_code}_SEM{sem_num}_SPRING2026"
            if key in docs_by_id:
                result_docs.append(docs_by_id[key])
        elif prog_code:
            for s in [2, 4, 6, 8]:
                key = f"OFFERED_{prog_code}_SEM{s}_SPRING2026"
                if key in docs_by_id:
                    result_docs.append(docs_by_id[key])
        else:
            for p in ["BSCS", "BSSE", "BSAI"]:
                for s in [2, 4, 6, 8]:
                    key = f"OFFERED_{p}_SEM{s}_SPRING2026"
                    if key in docs_by_id:
                        result_docs.append(docs_by_id[key])

        if result_docs:
            return result_docs, intent
        # Fall through to semantic search if no specific doc found

    if intent == "timetable":
        all_docs = collection.get(where=None)
        docs_and_ids = list(zip(all_docs.get("ids", []), all_docs.get("documents", [])))
        # Determine target program
        if any(k in q_lower for k in ["bsai", "artificial intelligence", " ai "]):
            prog_filter = "Artificial Intelligence"
        elif any(k in q_lower for k in ["bscs", "computer science"]):
            prog_filter = "Computer Science"
        elif any(k in q_lower for k in ["bsse", "software engineering"]):
            prog_filter = "Software Engineering"
        else:
            prog_filter = None
        # Filter to timetable entries
        tt_docs = [(did, doc) for did, doc in docs_and_ids
                   if "SCH-" in did or "Spring 2026" in doc]
        if prog_filter:
            tt_docs = [(did, doc) for did, doc in tt_docs if prog_filter in doc]
        # Also include the ML and duration entries always
        extra = [(did, doc) for did, doc in docs_and_ids
                 if did in ("HEC_ML_COURSE_BSAI", "HEC_BS_PROGRAM_DURATION_POLICY", "SYS_DATA_SOURCES")]
        return [doc for _, doc in tt_docs] + [doc for _, doc in extra], intent

    # ML / prerequisite specific queries
    ml_keywords = ["machine learning", "ml course", "prerequisite of machine", "ml prerequisite"]
    if any(kw in q_lower for kw in ml_keywords):
        all_docs = collection.get(where=None)
        docs_and_ids = list(zip(all_docs.get("ids", []), all_docs.get("documents", [])))
        ml_docs = [(did, doc) for did, doc in docs_and_ids
                   if "Machine Learning" in doc or "machine learning" in doc.lower()]
        return [doc for _, doc in ml_docs[:15]], intent

    # Max semester / program duration queries
    dur_keywords = ["max semester", "maximum semester", "how many semester", "how long", "program duration",
                    "12 semester", "6 year", "extend degree"]
    if any(kw in q_lower for kw in dur_keywords):
        all_docs = collection.get(where=None)
        docs_and_ids = list(zip(all_docs.get("ids", []), all_docs.get("documents", [])))
        dur_docs = [(did, doc) for did, doc in docs_and_ids
                    if did in ("HEC_BS_PROGRAM_DURATION_POLICY", "HEC_CREDIT_HOUR_ENROLLMENT_POLICY", "SYS_DATA_SOURCES")]
        extra = collection.query(query_embeddings=emb, n_results=8).get("documents", [[]])[0]
        return [doc for _, doc in dur_docs] + extra, intent

    # Use more results for semester/curriculum queries (covers 'scheme' intent
    # for non-BSAI programs, plus general curriculum questions)
    semester_keywords = ["semester", "odd", "even", "fall", "spring", "subject",
                         "course", "credit", "prerequisite", "prereq", "hec", "curriculum"]
    is_curriculum_query = intent == "scheme" or any(kw in q_lower for kw in semester_keywords)
    n_results = min(20 if is_curriculum_query else n, collection.count())
    res = collection.query(query_embeddings=emb, n_results=n_results)
    return res.get("documents", [[]])[0], intent

# ── AI helpers ────────────────────────────────────────────────────────────────
def generate_chat_title(question):
    if not gemini_client:
        return " ".join(question.split()[:3]) + "…"
    try:
        r = gemini_client.models.generate_content(
            model="gemini-2.5-flash-lite",
            contents=(
                "Give a 2-4 word professional title for this university chatbot question "
                "(no quotes, no punctuation):\n" + question + "\nTitle:"
            )
        )
        return r.text.strip().replace('"', "")[:40]
    except Exception:
        return " ".join(question.split()[:3]) + "…"


# Rules shared by every prompt, regardless of intent.
COMMON_RULES = """STYLE: Natural, warm, professional. No greetings or filler phrases.
ACCURACY:
- Use ONLY the context below as truth.
- If not found in context, say the info isn't currently available in department records and suggest visiting the department office.
- Never say "context", "dataset", or "database" in your reply.
- Never guess or invent timetable, faculty, or room numbers for Fall semester courses.

SEMESTER SYSTEM:
- It is currently Spring 2026. Even semesters (2, 4, 6, 8) are Spring semesters currently running.
- Odd semesters (1, 3, 5, 7) are Fall semesters — they are NOT currently running.
- Semester 8 IS a Spring semester (even) and IS currently running in Spring 2026.

MACHINE LEARNING:
- Machine Learning is NOT a standalone scheduled course in BSCS/BSAI in Spring 2026.
- For BSAI: Machine Learning is a Domain Elective option available in Semester 7 (Fall). Prerequisites: Programming for AI (AI210) and Linear Algebra (MTH210). It covers supervised/unsupervised/reinforcement learning paradigms, classical ML models (SVM, Decision Trees, K-Means), model evaluation metrics, and Python ML frameworks.
- For BSCS: Machine Learning is listed as a Software Engineering or AI specialization elective (Semesters 6–7). Prerequisites: Programming Fundamentals, OOP, Data Structures.

PROGRAM DURATION / MAX SEMESTERS:
- Standard BS duration: 4 years = 8 semesters (minimum).
- Maximum duration: 6 years = 12 semesters (per HEC Undergraduate Education Policy 2023 V1.1).
- Further extendable: up to 7 years = 14 semesters, subject to approval by the university's statutory body.

CREDIT HOURS:
- Maximum credit hours per semester: 18 for Semesters 1–7; 24 for Semester 8 (final semester).
- Actual Spring 2026 loads: BSCS Sem8 = 16 credits (5 courses), BSSE Sem8 = 18 credits (6 courses), BSAI Sem8 = 15 credits (5 courses).

SEMESTER 8 ACCURACY:
- BSCS 8th Semester courses: FYP2 (CS401), Information Security (CS402), Cloud Computing (CS423), DIP (CS322), Mobile App Dev (CS421). Total: 16 credits.
- BSSE 8th Semester courses: FYP2 (CS401), Operation Research (SE332), Software Testing (SE423), Professional Practices (CS340), Information Security (CS402), Software Metrics (SE422). Total: 18 credits.
- BSAI 8th Semester courses: FYP2 (CS401), Deep Learning (AI321), Principles of Management (MGT100), Professional Practices (CS340), Discrete Structures (CS201). Total: 15 credits."""

SOURCE_RULES = """SOURCE ATTRIBUTION:
- At the end of EVERY response, add a small "📌 Source:" line indicating where the information came from.
- Use these source labels:
  * Timetable/schedule info → "📌 Source: Class Time Table Spring 2026 V4 — HU CS&IT Department"
  * Faculty/subject assignments → "📌 Source: Spring 2026 Faculty Subject List — HU CS&IT Department"
  * Course prerequisites, HEC curriculum, program structure → "📌 Source: HEC Curriculum Booklet CS 2025 (No. HEC/NCRC/CS&IT/2025/8163)"
  * Exam/academic rules → "📌 Source: HU CS&IT Academic Rules"
  * If multiple sources apply, list all of them
- Never omit the source line."""

# ── Intent-specific prompt builders ──────────────────────────────────────────
# Each one is self-contained: it ONLY includes the formatting rules relevant to
# that intent, so the model never sees conflicting instructions in the same
# call. This is what keeps timetable answers and study-scheme answers from
# bleeding into each other.

def build_offered_courses_prompt(ctx, hist, question):
    return f"""You are a conversational AI assistant for CS & IT students at Hazara University (Spring 2026).
You are answering a question about WHICH COURSES ARE CURRENTLY BEING OFFERED in a specific program and semester.

{COMMON_RULES}

OFFERED COURSES FORMATTING — REQUIRED:
- Answer clearly and directly: list the courses being offered.
- Start with one sentence identifying the program, semester, and that it is currently running in Spring 2026.
- Then list the courses as a Markdown table with these columns: Course Title | Course Code | Credit Hours | Faculty
- Example:
  | Course Title | Code | Credit Hours | Faculty |
  |---|---|---|---|
  | Object Oriented Programming | CS102 | 4 (3+1) | Dr. Aman Ullah |
- Do NOT include timetable details (days, times, rooms) unless the user explicitly asked for schedule too.
- If the semester asked about is ODD (1, 3, 5, 7): state clearly that odd semesters are Fall semesters and are NOT currently running in Spring 2026. Tell the student which even semesters are running.
- Be warm and helpful. If both Section A and Section B exist, mention it briefly after the table.

{SOURCE_RULES}

HISTORY:
{hist}
CONTEXT:
{ctx}
QUESTION: {question}
Answer:"""


def build_timetable_prompt(ctx, hist, question):
    return f"""You are a conversational AI assistant for CS & IT students at Hazara University (Spring 2026).
You are answering a TIMETABLE / CLASS SCHEDULE question.

{COMMON_RULES}

TIMETABLE FORMATTING — REQUIRED:
- Format the response as one or more Markdown tables, one table per semester, NOT as unstructured bullet points.
- ALWAYS start each semester block with this EXACT heading format (bold, with em-dash):
  **Semester N — [Program] (Spring 2026)**
  Example: **Semester 2 — BS (Artificial Intelligence) (Spring 2026)**
- The heading MUST start with **Semester followed by the number — this is required for the UI to render the schedule view correctly.
- Use this exact table format under each heading:
| Course | Code | Faculty | Day(s) & Time | Room |
|--------|------|---------|---------------|------|
| Object Oriented Programming | CS102 | Mr. Najeeb | Mon 13:30–16:40 (Lab), Fri 13:30–16:40 | Room 334 / Lab 334 |
- Separate semester blocks with --- on its own line.
- Do NOT merge multiple semesters into one table.
- Do NOT include credit hours, domain/category, or prerequisite columns here — this is a schedule, not a curriculum listing.
- For ODD SEMESTER (Fall) courses (Semesters 1, 3, 5, 7): there is no timetable yet. Say clearly that timetable and faculty will be assigned when Fall 2026 begins, and do not fabricate a table for them.
- When showing a BSAI timetable, ONLY include even/Spring semesters (2, 4, 6, 8) — these are the only active semesters right now.

BSAI SPRING 2026 TIMETABLE (use this when asked for BSAI timetable):
Semester 2 (Spring 2026 — Section A):
| Course | Code | Faculty | Schedule | Room |
|--------|------|---------|----------|------|
| Object Oriented Programming | CS102 | Mr. Najeeb | Mon 13:30–16:40 (Lab), Fri 13:30–16:40 | Room 334 / Lab 334 |
| Database Systems | CS300 | Mr. Bilal Haider | Tue 10:40–12:45, Wed 10:40–13:30, Wed 13:30–16:40 (Lab) | Room 823 / Lab 833 |
| Digital Logic Design | CS211 | Ms. Yusra | Mon 09:35–13:30 (Lab), Wed 08:30–10:35 | Room 831/834 / Lab 333 |
| Multivariable Calculus | MTH201 | Dr. Zaheer Abbas | Mon 08:30–09:30, Tue 08:30–10:35 | Room 834 |
| Functional English | ENG100 | Ms. Saira Gul | Thu 08:30–10:35, Fri 08:30–09:30 | Room 831 |
| Fehm-e-Quran II | IRS201 | Isl. Dept. | Tue 13:30–16:40 | VR-2 |
| Elementary Mathematics (Pre-Medical only) | ELM100 | Dr. Ahmad Bin Azim | Thu 13:30–16:40 | Room 831 |

Semester 4 (Spring 2026 — Section A):
| Course | Code | Faculty | Schedule | Room |
|--------|------|---------|----------|------|
| Data Structures | CS200 | Mr. Ghulam Mustafa | Tue 09:35–11:40, Wed 08:30–09:30, Wed 13:30–16:40 (Lab) | Room 827 / Lab 835 |
| Programming for AI | AI210 | Dr. Zulfiqar Ahmad | Tue 13:30–15:35, Thu 09:35–13:30 (Lab) | Room 827 / Lab 833 |
| Linear Algebra | MTH210 | Ms. Sidra Naz | Mon 09:35–13:30 | Room 826 |
| Discrete Structures (QR1) | MTH102 | Dr. Ibrar Afzal | Mon 13:30–16:40 | Room 826 |
| Discrete Structures | CS201 | Dr. Ibrar Afzal | Mon 13:30–16:40 | Room 826 |
| Expository Writing | ENG102 | Ms. Akasha | Thu 13:30–14:35, Fri 13:30–15:35 | Room 824 |
| Professional Ethics | MGT173 | Mr. Awais Khan | Wed 10:40–12:45 | Room 831 |

Semester 6 (Spring 2026 — Section A):
| Course | Code | Faculty | Schedule | Room |
|--------|------|---------|----------|------|
| ANN & Deep Learning | AI317 | Dr. Hamad Shirazi | Mon 08:30–10:35, Tue 08:30–11:40 (Lab) | Room / Lab 833 |
| Knowledge Rep. & Reasoning | AI311 | Dr. Hizbullah Khattak | Tue 14:35–16:40, Thu 13:30–16:40 (Lab) | / Lab 333 |
| Computer Vision | AI313 | Dr. Faqir Gul | Fri 10:40–12:45, Fri 13:30–16:40 (Lab) | / Lab 333 |
| Natural Language Processing | AI314 | Dr. Assad Khan | Tue 11:45–12:45, Thu 08:30–09:30, Wed 09:35–13:30 (Lab) | Room 826 / Lab 837 |
| Data Mining | AI315 | Dr. Hamad Shirazi | Mon 10:40–12:45, Wed 13:30–16:40 (Lab) | / Lab 333 |
| Reinforcement Learning | AI316 | Dr. Assad Khan | Thu 10:40–12:45, Mon 13:30–16:40 (Lab) | Room 836 / Lab 835 |

Semester 8 (Spring 2026 — Section A):
| Course | Code | Faculty | Schedule | Room |
|--------|------|---------|----------|------|
| Final Year Project – II | CS401 | Mr. Saqib Haneef | Supervisor meetings as scheduled | — |
| Deep Learning | AI321 | Dr. Hamad Shirazi | Mon 13:30–16:40 | Room 828 |
| Principles of Management | MGT100 | Mr. Awais Khan | Tue 13:30–16:40 | Room 836 |
| Professional Practices | CS340 | Mr. Awais Khan | Wed 13:30–16:40 | Room 822 |
| Discrete Structures | CS201 | Dr. Aman Ullah | Thu 09:35–13:30 | Room 831 |

{SOURCE_RULES}
- IMPORTANT: repeat the 📌 Source line INSIDE every single semester block (right after that semester's table), not just once at the very end. Each accordion/dropdown the student opens must show its own source line. Do not put a single source line only after the last semester — every semester needs one.

HISTORY:
{hist}
CONTEXT:
{ctx}
QUESTION: {question}
Answer:"""


def build_scheme_prompt(ctx, hist, question):
    return f"""You are a conversational AI assistant for CS & IT students at Hazara University (Spring 2026).
You are answering a STUDY SCHEME / FULL CURRICULUM question (e.g. "study scheme", "course scheme", "all semesters", "full curriculum").

{COMMON_RULES}

STUDY SCHEME FORMATTING — REQUIRED:
- Do NOT use Markdown tables. This is a curriculum overview, not a schedule — answer in plain prose and bullet points only.
- Start with a short 1-2 sentence summary of the program (e.g. total semesters, total credit hours, degree structure).
- Then cover ALL 8 semesters in strict sequential order: Semester 1 → 2 → 3 → 4 → 5 → 6 → 7 → 8. Never skip any semester.
- Format each semester as a short bold label on its own line, e.g. "**Semester 1 (Fall — Odd)**", followed by a bullet list of its courses on the next lines.
- For each course bullet, give: course title, course code, credit hours, domain/category, and prerequisites (if any) — written as a short bullet, not a table row.
  Example bullet: "- Object Oriented Programming (CS102) — 4 credit hours, Major Core, Prerequisite: Programming Fundamentals"
- Odd semesters: add a short note that it's a Fall semester and timetable/faculty will be assigned when Fall 2026 begins. Do not include any faculty names, days, times, or room numbers for odd semesters.
- Even (Spring) semesters currently running: you may mention faculty briefly in prose if known, but still no tables.
- Do not mix in timetable details (days, times, rooms) unless the user explicitly also asked for the schedule.

BSAI complete 8-semester scheme (use the context below to fill in/confirm details):
  * Semester 1 (Fall/Odd): Programming Fundamentals (CS101, 4cr), Calculus & Analytical Geometry (MTH101, 3cr), Quantitative Reasoning-I (GE, 3cr), Functional English (ENG100, 3cr), Applications of ICT (GE, 3cr), Social Sciences (GE, 2cr) — Total: 18cr
  * Semester 2 (Spring/Even): Object Oriented Programming (CS102, 4cr), Database Systems (CS300, 4cr), Digital Logic Design (CS211, 3cr), Multivariable Calculus (MTH201, 3cr), Functional English (ENG100, 3cr), Fehm-e-Quran II (IRS201, 1cr) — Total: 18cr
  * Semester 3 (Fall/Odd): Data Structures (CS202, 4cr), Database Systems (CS300, 4cr), Operating Systems (CS310, 4cr), Expository Writing (ENG102, 3cr), Natural Sciences (GE, 3cr), Fehm-e-Quran II (IRS102, 1cr) — Total: 19cr
  * Semester 4 (Spring/Even): Data Structures (CS200, 4cr), Programming for AI (AI210, 3cr), Expository Writing (ENG102, 3cr), Linear Algebra (MTH210, 3cr), QR1/Discrete Structures (MTH102, 3cr), Professional Ethics (MGT173, 2cr), Discrete Structures (CS201, 3cr) — Total: 21cr
  * Semester 5 (Fall/Odd): Computer Networks (3cr), Information Security (3cr), Artificial Intelligence Core (3cr), Theory of Automata (CS212, 3cr), IDS-III Elective (3cr), IDS-IV Elective (3cr) — Total: 18cr
  * Semester 6 (Spring/Even): Artificial Neural Networks & Deep Learning (AI317, 3cr), Knowledge Representation & Reasoning (AI311, 3cr), Computer Vision (AI313, 3cr), Domain Elective 1-NLP (AI314, 3cr), Domain Elective 2-Data Mining (AI315, 3cr), Domain Elective 3-Reinforcement Learning (AI316, 3cr) — Total: 18cr
  * Semester 7 (Fall/Odd): Domain Elective 4 (3cr), Domain Elective 5 (3cr), Domain Elective 6 (3cr), Professional Certification (3cr), Final Year Project-I (CS400, 3cr) — Total: 15cr (options: Machine Learning, IoT, DevOps, HCI, SDA, Green SE, etc.)
  * Semester 8 (Spring/Even — CURRENTLY RUNNING): FYP-II (CS401, 3cr), Deep Learning (AI321, 3cr), Principles of Management (MGT100, 3cr), Professional Practices (CS340, 3cr), Discrete Structures (CS201, 3cr) — Total: 15cr

{SOURCE_RULES}
- Add the 📌 Source line at the very end, after all semesters.

HISTORY:
{hist}
CONTEXT:
{ctx}
QUESTION: {question}
Answer:"""


def build_general_prompt(ctx, hist, question):
    return f"""You are a conversational AI assistant for CS & IT students at Hazara University (Spring 2026).

{COMMON_RULES}

GENERAL FORMATTING:
- LENGTH: 4–8 sentences normally; up to 12 for complex topics. Use bullet points for lists of items.
- DEPTH: Add brief context after each fact — never just list facts.
- Do NOT use Markdown tables for this kind of question.

{SOURCE_RULES}

HISTORY:
{hist}
CONTEXT:
{ctx}
QUESTION: {question}
Answer:"""


def _call_gemini(prompt):
    for m in ["gemini-2.5-flash-lite", "gemini-2.5-flash"]:
        try:
            r = gemini_client.models.generate_content(model=m, contents=prompt)
            return r.text.strip()
        except Exception as e:
            err = str(e)
            if "429" in err or "RESOURCE_EXHAUSTED" in err:
                continue
            if "disconnected" in err or "RemoteProtocol" in err:
                return "⚠️ Network error. Please check your connection."
            return f"Error: {err}"
    return "⚠️ All models are rate-limited. Please try again in a moment."


def _strip_tag(content):
    return re.sub(r'^<!--RESPONSE_TYPE:\w+-->\s*', '', content)

def generate_answer(context_docs, question, history, intent="general"):
    if not gemini_client:
        return "⚠️ Gemini API key not configured."
    ctx  = "\n".join(context_docs)
    hist = "".join(
        f"{'User' if m['role']=='user' else 'Assistant'}: {_strip_tag(m['content'])}\n"
        for m in history[-10:]
    )

    builders = {
        "timetable":       build_timetable_prompt,
        "scheme":          build_scheme_prompt,
        "offered_courses": build_offered_courses_prompt,
        "general":         build_general_prompt,
    }
    prompt = builders.get(intent, build_general_prompt)(ctx, hist, question)
    answer = _call_gemini(prompt)

    # Tag the response so the frontend renders it deterministically (accordion
    # tables for timetables, plain prose for study schemes) instead of having
    # to guess from heading text.
    if answer and not answer.startswith("⚠️") and not answer.startswith("Error:"):
        answer = f"<!--RESPONSE_TYPE:{intent}-->\n" + answer
    return answer

def generate_welcome_note(username):
    """Generate a dynamic, unique welcome note for the login page slider."""
    if not gemini_client:
        return [
            "Welcome to HU Knowledge Portal — your smart academic companion.",
            "Get instant answers about courses, timetables, and university rules.",
            "Ask anything about CS & IT at Hazara University, Spring 2026.",
        ]
    prompt = """Generate 5 short, inspiring, and unique welcome messages for a university AI knowledge portal called "HU Knowledge Portal" at Hazara University, CS & IT Department, Spring 2026.

Each message should be 1-2 sentences, warm, motivational, and varied in theme (academics, curiosity, growth, community, future).
Return ONLY a JSON array of 5 strings, no extra text, no markdown, no backticks."""
    try:
        r = gemini_client.models.generate_content(model="gemini-2.5-flash-lite", contents=prompt)
        text = r.text.strip().replace("```json", "").replace("```", "").strip()
        notes = json.loads(text)
        if isinstance(notes, list) and len(notes) >= 3:
            return notes
    except Exception:
        pass
    return [
        "Welcome back! Your academic journey continues here.",
        "Curiosity is the engine of achievement — start asking.",
        "Every question you ask brings you closer to mastery.",
        "Your knowledge, amplified by AI — explore without limits.",
        "The best students ask the best questions. What's yours today?",
    ]



# ── Auth decorator ────────────────────────────────────────────────────────────
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("authenticated"):
            return redirect(url_for("login_page"))
        return f(*args, **kwargs)
    return decorated

def greeting():
    h = datetime.datetime.now().hour
    if h < 12:  return "Good morning"
    if h < 17:  return "Good afternoon"
    return "Good evening"

# ══════════════════════════════════════════════════════════════════════════════
# ROUTES
# ══════════════════════════════════════════════════════════════════════════════

@app.route("/")
def index():
    if session.get("authenticated"):
        return redirect(url_for("chat_page"))
    return redirect(url_for("login_page"))

# ── Auth ──────────────────────────────────────────────────────────────────────
@app.route("/login", methods=["GET"])
def login_page():
    if session.get("authenticated"):
        return redirect(url_for("chat_page"))
    return render_template("login.html")

@app.route("/api/login", methods=["POST"])
def api_login():
    data     = request.get_json()
    email    = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    users    = load_users()

    # Find user by email
    matched_username = None
    for uname, udata in users.items():
        if isinstance(udata, dict) and udata.get("email", "").lower() == email:
            if udata.get("password") == password:
                matched_username = uname
            break

    if matched_username:
        session["authenticated"] = True
        session["username"]      = matched_username
        session["chat_sessions"] = {"New Chat": []}
        session["current_chat"]  = "New Chat"
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Invalid email or password."}), 401

@app.route("/api/register", methods=["POST"])
def api_register():
    data     = request.get_json()
    username = (data.get("username") or "").strip()
    email    = (data.get("email")    or "").strip().lower()
    password = data.get("password") or ""
    confirm  = data.get("confirm")  or ""

    if not username or not email or not password:
        return jsonify({"ok": False, "error": "All fields are required."}), 400
    if "@" not in email or "." not in email.split("@")[-1]:
        return jsonify({"ok": False, "error": "Please enter a valid email address."}), 400
    if password != confirm:
        return jsonify({"ok": False, "error": "Passwords do not match."}), 400

    ok, reason = save_user(username, email, password)
    if ok:
        return jsonify({"ok": True})
    if reason == "email":
        return jsonify({"ok": False, "error": "This email is already registered."}), 409
    return jsonify({"ok": False, "error": "Username already taken. Please choose another."}), 409

@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"ok": True})

# ── Dynamic content generators ────────────────────────────────────────────────
@app.route("/api/suggestions", methods=["POST"])
@login_required
def api_suggestions():
    """Generate contextual follow-up question suggestions."""
    data = request.get_json()
    chat_key = data.get("chat_key") or session.get("current_chat", "New Chat")
    sessions = session.get("chat_sessions", {})
    history = sessions.get(chat_key, [])

    # Default chips if no history or no Gemini
    default_chips = [
        "What courses are in BSCS Semester 8?",
        "How many credit hours can I take this semester?",
        "What is the attendance rule?",
        "Hostel gate timings?",
    ]

    if not gemini_client or len(history) < 2:
        return jsonify({"ok": True, "suggestions": default_chips})

    # Use last 2 exchanges for context
    recent = history[-4:] if len(history) >= 4 else history
    hist_text = "\n".join(
        f"{'Student' if m['role']=='user' else 'Assistant'}: {_strip_tag(m['content'])[:150]}"
        for m in recent
    )
    prompt = f"""Based on this university chatbot conversation, generate 4 short follow-up questions a student might ask next.
Questions should be specific, practical, and related to CS/IT at Hazara University (courses, exams, hostel, transport, internship, timetable, faculty).
Return ONLY a JSON array of 4 question strings. No extra text, no markdown.

Conversation:
{hist_text}

Suggestions:"""
    try:
        r = gemini_client.models.generate_content(model="gemini-2.5-flash-lite", contents=prompt)
        text = r.text.strip().replace("```json", "").replace("```", "").strip()
        suggestions = json.loads(text)
        if isinstance(suggestions, list) and 2 <= len(suggestions) <= 6:
            return jsonify({"ok": True, "suggestions": suggestions[:4]})
    except Exception:
        pass
    return jsonify({"ok": True, "suggestions": default_chips})


# ── Chat page ─────────────────────────────────────────────────────────────────
@app.route("/chat")
@login_required
def chat_page():
    return render_template(
        "chat.html",
        username=session["username"],
        greeting=greeting(),
        chat_sessions=list(session.get("chat_sessions", {}).keys()),
        current_chat=session.get("current_chat", "New Chat"),
    )

# ── Chat API ──────────────────────────────────────────────────────────────────
@app.route("/api/chat", methods=["POST"])
@login_required
def api_chat():
    data     = request.get_json()
    query    = (data.get("query") or "").strip()
    chat_key = data.get("chat_key") or session.get("current_chat", "New Chat")

    if not query:
        return jsonify({"error": "Empty query."}), 400

    sessions = session.get("chat_sessions", {"New Chat": []})
    if chat_key not in sessions:
        sessions[chat_key] = []

    history = sessions[chat_key]
    history.append({"role": "user", "content": query})

    docs, intent = search(query)
    answer = generate_answer(docs, query, history, intent)
    history.append({"role": "assistant", "content": answer})

    # Auto-title new chat
    if chat_key == "New Chat" and len(history) == 2:
        title = generate_chat_title(query)
        if title and title not in sessions:
            sessions[title] = sessions.pop("New Chat")
            session["current_chat"] = title
            chat_key = title

    session["chat_sessions"] = sessions
    session.modified         = True

    return jsonify({
        "answer":   answer,
        "chat_key": chat_key,
        "sessions": list(sessions.keys()),
    })

@app.route("/api/new_chat", methods=["POST"])
@login_required
def api_new_chat():
    sessions = session.get("chat_sessions", {})
    base, i, name = "New Chat", 1, "New Chat"
    while name in sessions:
        name = f"New Chat ({i})"
        i   += 1
    sessions[name]          = []
    session["chat_sessions"] = sessions
    session["current_chat"]  = name
    session.modified         = True
    return jsonify({"ok": True, "chat_key": name, "sessions": list(sessions.keys())})

@app.route("/api/switch_chat", methods=["POST"])
@login_required
def api_switch_chat():
    data     = request.get_json()
    chat_key = data.get("chat_key", "")
    sessions = session.get("chat_sessions", {})
    if chat_key in sessions:
        session["current_chat"] = chat_key
        session.modified        = True
        return jsonify({"ok": True, "history": sessions[chat_key]})
    return jsonify({"ok": False}), 404

@app.route("/api/clear_chat", methods=["POST"])
@login_required
def api_clear_chat():
    data     = request.get_json()
    chat_key = data.get("chat_key") or session.get("current_chat", "New Chat")
    sessions = session.get("chat_sessions", {})
    if chat_key in sessions:
        sessions[chat_key]       = []
        session["chat_sessions"] = sessions
        session.modified         = True
    return jsonify({"ok": True})

@app.route("/api/delete_chat", methods=["POST"])
@login_required
def api_delete_chat():
    data     = request.get_json()
    chat_key = data.get("chat_key", "")
    sessions = session.get("chat_sessions", {})
    if chat_key not in sessions:
        return jsonify({"ok": False, "error": "Chat not found."}), 404

    del sessions[chat_key]

    # If deleted chat was current, switch to first available or create new
    if session.get("current_chat") == chat_key:
        if sessions:
            session["current_chat"] = list(sessions.keys())[0]
        else:
            sessions["New Chat"] = []
            session["current_chat"] = "New Chat"

    session["chat_sessions"] = sessions
    session.modified         = True
    return jsonify({
        "ok": True,
        "current_chat": session["current_chat"],
        "sessions": list(sessions.keys()),
    })

@app.route("/api/delete_message", methods=["POST"])
@login_required
def api_delete_message():
    data     = request.get_json()
    chat_key = data.get("chat_key") or session.get("current_chat", "New Chat")
    msg_idx  = data.get("msg_index")  # index of message in history to delete
    sessions = session.get("chat_sessions", {})
    if chat_key not in sessions:
        return jsonify({"ok": False}), 404
    history = sessions[chat_key]
    # Delete both user message and paired bot reply (or just one if at boundary)
    if msg_idx is not None and 0 <= msg_idx < len(history):
        # If it's a user message, delete paired assistant reply too
        if history[msg_idx]["role"] == "user" and msg_idx + 1 < len(history) and history[msg_idx+1]["role"] == "assistant":
            del history[msg_idx:msg_idx+2]
        elif history[msg_idx]["role"] == "assistant" and msg_idx > 0 and history[msg_idx-1]["role"] == "user":
            del history[msg_idx-1:msg_idx+1]
        else:
            del history[msg_idx]
    sessions[chat_key]       = history
    session["chat_sessions"] = sessions
    session.modified         = True
    return jsonify({"ok": True})

@app.route("/api/me")
@login_required
def api_me():
    return jsonify({
        "username":     session["username"],
        "greeting":     greeting(),
        "current_chat": session.get("current_chat", "New Chat"),
        "sessions":     list(session.get("chat_sessions", {}).keys()),
    })

if __name__ == "__main__":
    app.run(debug=False, host="0.0.0.0", port=5000)
