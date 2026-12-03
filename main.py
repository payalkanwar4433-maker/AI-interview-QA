import uuid
import tempfile
import secrets
import os
from pathlib import Path
from datetime import datetime, timedelta, timezone

import jwt

from dotenv import load_dotenv
from pwdlib import PasswordHash
from itsdangerous import URLSafeTimedSerializer, BadSignature

from fastapi import (
    FastAPI,
    Form,
    Request,
    File,
    UploadFile,
    HTTPException,
)
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, User, InterviewSession
from migrations.add_scoring_and_question_types import ensure_schema_updated
from evaluator import evaluate_interview, execute_python_code
from test_groq import get_interview_questions

from pypdf import PdfReader
from docx import Document


# APP SETTINGS

load_dotenv()

app = FastAPI()

BASE_DIR = Path(__file__).resolve().parent

STATIC_FOLDER = BASE_DIR / "static"
TEMPLATE_FOLDER = BASE_DIR / "templates"

app.mount(
    "/static",
    StaticFiles(directory=str(STATIC_FOLDER)),
    name="static",
)

templates = Jinja2Templates(
    directory=str(TEMPLATE_FOLDER)
)


RESUME_FOLDER = BASE_DIR / "resumes"
RESUME_FOLDER.mkdir(parents=True, exist_ok=True)


# =========================
# DATABASE CONNECTION
# =========================


# =========================
# DATABASE CONNECTION
# =========================

DATABASE_URL = os.getenv("DATABASE_URL")

# Keep SQLite as a local development fallback.
if not DATABASE_URL:
    DATABASE_URL = f"sqlite:///{BASE_DIR / 'users.db'}"

# Render PostgreSQL URL compatibility.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgres://",
        "postgresql://",
        1
    )

engine_options = {
    "pool_pre_ping": True
}

# SQLite needs this setting; PostgreSQL does not.
if DATABASE_URL.startswith("sqlite"):
    engine_options["connect_args"] = {
        "check_same_thread": False
    }

engine = create_engine(
    DATABASE_URL,
    **engine_options
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)

ensure_schema_updated(engine)


# =========================
# PASSWORD AND JWT SETTINGS
# =========================

password_hash = PasswordHash.recommended()

# Create a persistent secret key if one does not exist.
secret_file = BASE_DIR / ".secret_key"

if secret_file.exists():
    SECRET_KEY = secret_file.read_text(
        encoding="utf-8"
    ).strip()
else:
    SECRET_KEY = secrets.token_hex(32)
    secret_file.write_text(
        SECRET_KEY,
        encoding="utf-8",
    )

if not SECRET_KEY:
    raise RuntimeError("JWT secret key is empty")

ALGORITHM = "HS256"
TOKEN_MINUTES = 120

# Signed token used to identify the quiz at submission time.
quiz_serializer = URLSafeTimedSerializer(
    SECRET_KEY,
    salt="docuai-interview-answers",
)


# =========================
# RESUME TEXT EXTRACTION
# =========================

def extract_resume_text(file_path: Path) -> str:
    """Extract readable text from a PDF or DOCX resume."""

    extension = file_path.suffix.lower()

    if extension == ".pdf":
        reader = PdfReader(str(file_path))

        text = "\n".join(
            page.extract_text() or ""
            for page in reader.pages
        )

    elif extension == ".docx":
        document = Document(str(file_path))

        text = "\n".join(
            paragraph.text
            for paragraph in document.paragraphs
        )

    else:
        raise ValueError(
            "Text extraction supports PDF and DOCX only"
        )

    if not text.strip():
        raise ValueError(
            "No readable text found in the resume"
        )

    return text


def get_latest_resume_text(user_id: int):
    """Read the most recently modified readable resume for a user, then delete the file.
    Returns the extracted text or None.
    """
    user_folder = RESUME_FOLDER / str(user_id)

    if not user_folder.exists():
        return None

    files = [
        path
        for path in user_folder.iterdir()
        if path.is_file()
        and path.suffix.lower() in {".pdf", ".docx"}
    ]

    if not files:
        return None

    latest_file = max(
        files,
        key=lambda path: path.stat().st_mtime,
    )
    try:
        text = extract_resume_text(latest_file)
    except (ValueError, OSError):
        text = None
    # Delete the file after processing to avoid permanent storage
    try:
        latest_file.unlink()
    except OSError:
        pass
    # If folder is empty, remove it
    try:
        if not any(user_folder.iterdir()):
            user_folder.rmdir()
    except OSError:
        pass
    return text


def has_pending_resume(user_id: int) -> bool:
    """Return True if the user has an uploaded resume ready for the next interview."""
    user_folder = RESUME_FOLDER / str(user_id)
    if not user_folder.exists():
        return False
    return any(
        path.is_file() and path.suffix.lower() in {".pdf", ".docx"}
        for path in user_folder.iterdir()
    )


# =========================
# CREATE LOGIN TOKEN
# =========================

def make_login_token(email: str):
    expiry = datetime.now(timezone.utc) + timedelta(
        minutes=TOKEN_MINUTES
    )

    payload = {
        "sub": email,
        "exp": expiry,
    }

    return jwt.encode(
        payload,
        SECRET_KEY,
        algorithm=ALGORITHM,
    )


# =========================
# GET CURRENT USER
# =========================

def get_current_user(request: Request):
    token = request.cookies.get("access_token")

    if not token:
        return None

    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
        )

        email = payload.get("sub")

        if not email:
            return None

    except jwt.InvalidTokenError:
        return None

    db = SessionLocal()

    try:
        return db.query(User).filter(
            User.email == email
        ).first()
    finally:
        db.close()


# =========================
# HOME PAGE
# =========================

@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse(
        "/dashboard",
        status_code=303,
    )


# =========================
# LOGIN PAGE
# =========================

@app.get("/login", response_class=HTMLResponse)
def login_page(
    request: Request,
    registered: str = "",
):
    success = (
        "Registration successful. Please login."
        if registered == "1"
        else None
    )

    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"success": success},
    )


# =========================
# REGISTER PAGE
# =========================

@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="register.html",
        context={},
    )


# =========================
# REGISTER API
# =========================

@app.post("/register")
def register(
    request: Request,
    name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    confirm_password: str = Form(...),
):
    name = name.strip()
    email = email.strip().lower()

    if not name:
        return templates.TemplateResponse(
            request=request,
            name="register.html",
            context={"error": "Name is required"},
            status_code=400,
        )

    if password != confirm_password:
        return templates.TemplateResponse(
            request=request,
            name="register.html",
            context={"error": "Passwords do not match"},
            status_code=400,
        )

    db = SessionLocal()

    try:
        existing_user = db.query(User).filter(
            User.email == email
        ).first()

        if existing_user:
            return templates.TemplateResponse(
                request=request,
                name="register.html",
                context={
                    "error": "Email already registered"
                },
                status_code=400,
            )

        user = User(
            name=name,
            email=email,
            password=password_hash.hash(password),
        )

        db.add(user)
        db.commit()

    finally:
        db.close()

    return RedirectResponse(
        "/login?registered=1",
        status_code=303,
    )


# =========================
# LOGIN API
# =========================

@app.post("/login")
def login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
):
    email = email.strip().lower()

    db = SessionLocal()

    try:
        user = db.query(User).filter(
            User.email == email
        ).first()

        if not user or not password_hash.verify(
            password,
            user.password,
        ):
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    "error": "Invalid email or password"
                },
                status_code=401,
            )

        user_email = user.email

    finally:
        db.close()

    response = RedirectResponse(
        "/dashboard",
        status_code=303,
    )

    response.set_cookie(
        key="access_token",
        value=make_login_token(user_email),
        httponly=True,
        max_age=TOKEN_MINUTES * 60,
        samesite="lax",
        secure=False,  # Set True when deployed using HTTPS.
    )

    return response


# =========================
# DASHBOARD API
# =========================

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    user = get_current_user(request)

    if not user:
        return RedirectResponse(
            "/login",
            status_code=303,
        )

    db = SessionLocal()
    try:
        completed_count = (
            db.query(InterviewSession)
            .filter(
                InterviewSession.user_id == user.id,
                InterviewSession.is_completed.is_(True),
            )
            .count()
        )
    finally:
        db.close()

    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "user": user,
            "uploaded": (
                request.query_params.get("uploaded") == "1"
            ),
            "has_resume": has_pending_resume(user.id),
            "completed_count": completed_count,
        },
    )


# =========================
# LOGOUT API
# =========================

@app.get("/logout")
def logout():
    response = RedirectResponse(
        "/login",
        status_code=303,
    )

    response.delete_cookie("access_token")

    return response


# =========================
# UPLOAD RESUME API
# =========================

@app.post("/upload-resume")
def upload_resume(
    request: Request,
    resume: UploadFile = File(...),
):
    user = get_current_user(request)

    if not user:
        resume.file.close()

        return RedirectResponse(
            "/login",
            status_code=303,
        )

    original_filename = Path(
        resume.filename or ""
    ).name

    extension = Path(
        original_filename
    ).suffix.lower()

    # DOC files can be stored, but text extraction below
    # supports PDF and DOCX only.
    allowed_extensions = {
        ".pdf",
        ".doc",
        ".docx",
    }

    if not original_filename or extension not in allowed_extensions:
        resume.file.close()

        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "user": user,
                "error": "Only PDF, DOC and DOCX files are allowed",
                "uploaded": False,
            },
            status_code=400,
        )

    user_folder = RESUME_FOLDER / str(user.id)
    user_folder.mkdir(
        parents=True,
        exist_ok=True,
    )

    saved_path = user_folder / (
        f"{uuid.uuid4().hex}{extension}"
    )

    try:
        # Limit uploads to 10 MB.
        max_size = 10 * 1024 * 1024
        total_size = 0

        with saved_path.open("wb") as output_file:
            while True:
                chunk = resume.file.read(1024 * 1024)

                if not chunk:
                    break

                total_size += len(chunk)

                if total_size > max_size:
                    raise HTTPException(
                        status_code=413,
                        detail="Resume must be 10 MB or smaller",
                    )

                output_file.write(chunk)

    except HTTPException:
        if saved_path.exists():
            saved_path.unlink()
        raise

    except OSError:
        if saved_path.exists():
            saved_path.unlink()

        raise HTTPException(
            status_code=500,
            detail="Could not save resume",
        )

    finally:
        resume.file.close()

    return RedirectResponse(
        "/dashboard?uploaded=1",
        status_code=303,
    )


# =========================
# START INTERVIEW API
# =========================

@app.post(
    "/start-interview",
    response_class=HTMLResponse,
)
def start_interview(
    request: Request,
    difficulty: str = Form(...),
    interview_type: str = Form(...),
):
    user = get_current_user(request)

    if not user:
        return RedirectResponse(
            "/login",
            status_code=303,
        )

    difficulty = difficulty.strip().lower()
    interview_type = interview_type.strip()

    if difficulty not in {
        "easy",
        "medium",
        "hard",
    }:
        raise HTTPException(
            status_code=400,
            detail="Invalid difficulty",
        )

    if interview_type not in {
        "Technical",
        "HR",
        "Behavioral",
        "Mixed",
    }:
        raise HTTPException(
            status_code=400,
            detail="Invalid interview type",
        )

    # Read resume text if a readable PDF/DOCX is available.
    resume_text = get_latest_resume_text(user.id)

    try:
        data = get_interview_questions(
            difficulty=difficulty,
            interview_type=interview_type,
            resume_text=resume_text,
        )
    except Exception as e:
        print("GROQ ERROR:", repr(e))

        raise HTTPException(
            status_code=502,
            detail="Could not generate interview questions",
        )

    questions = (
        data.get("questions", [])
        if isinstance(data, dict)
        else data
    )

    if not isinstance(questions, list) or not questions:
        raise HTTPException(
            status_code=502,
            detail="No questions were generated",
        )

    # Validate questions and prepare database fields.
    questions_data = []
    options_data = {}
    answers_data = {}
    public_questions = []

    mcq_max = 0.0
    theory_max = 0.0
    coding_max = 0.0

    for question in questions:
        if not isinstance(question, dict):
            raise HTTPException(
                status_code=502,
                detail="Invalid question format",
            )

        q_type = str(question.get("type", "mcq")).strip().lower()
        number = str(question.get("question_number", ""))
        if not number or not question.get("question"):
            raise HTTPException(
                status_code=502,
                detail="A question is missing required fields",
            )

        if q_type == "mcq":
            options = question.get("options")
            answer = question.get("answer")
            if not isinstance(options, dict) or set(options) != {"A", "B", "C", "D"}:
                raise HTTPException(
                    status_code=502,
                    detail="Each MCQ must have options A, B, C and D",
                )
            if answer not in {"A", "B", "C", "D"}:
                raise HTTPException(
                    status_code=502,
                    detail="Invalid correct answer",
                )
            max_marks = float(question.get("max_marks", 1))
            mcq_max += max_marks
            options_data[number] = options
            answers_data[number] = answer
            public_questions.append({
                "question_number": question["question_number"],
                "type": "mcq",
                "question": question["question"],
                "options": options,
                "max_marks": int(max_marks),
            })

        elif q_type == "theory":
            max_marks = float(question.get("max_marks", 5))
            theory_max += max_marks
            answers_data[number] = {
                "expected_key_points": question.get("expected_key_points", []),
                "sample_answer": question.get("sample_answer", ""),
            }
            public_questions.append({
                "question_number": question["question_number"],
                "type": "theory",
                "question": question["question"],
                "max_marks": int(max_marks),
            })

        elif q_type == "coding":
            max_marks = float(question.get("max_marks", 10))
            coding_max += max_marks
            test_cases = question.get("test_cases", [])
            answers_data[number] = {
                "function_name": question.get("function_name", "solve"),
                "test_cases": test_cases,
                "sample_solution": question.get("sample_solution", ""),
            }
            public_questions.append({
                "question_number": question["question_number"],
                "type": "coding",
                "title": question.get("title", f"Coding Challenge {number}"),
                "question": question["question"],
                "language": question.get("language", "python"),
                "function_name": question.get("function_name", "solve"),
                "starter_code": question.get("starter_code", ""),
                "sample_tests": test_cases[:2],
                "max_marks": int(max_marks),
            })

        else:
            raise HTTPException(
                status_code=502,
                detail=f"Unsupported question type: {q_type}",
            )

        questions_data.append(question)

    total_max = mcq_max + theory_max + coding_max

    # Create a separate database record for every interview.
    db = SessionLocal()

    try:
        interview = InterviewSession(
            user_id=user.id,
            difficulty=difficulty,
            interview_type=interview_type,
            questions_json=questions_data,
            options_json=options_data,
            answers_json=answers_data,
            user_answers_json={},
            total_questions=len(questions_data),
            correct_answers=0,
            score=0.0,
            max_score=total_max,
            mcq_score=0.0,
            mcq_max_score=mcq_max,
            theory_score=0.0,
            theory_max_score=theory_max,
            coding_score=0.0,
            coding_max_score=coding_max,
            percentage=0.0,
            evaluations_json=[],
            summary_json={},
            is_completed=False,
            created_at=datetime.utcnow(),
        )

        db.add(interview)
        db.commit()
        db.refresh(interview)

        interview_id = interview.id

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()

    # Signed token ties submission to the logged-in user and DB session.
    quiz_token = quiz_serializer.dumps({
        "user_id": user.id,
        "session_id": interview_id,
        "difficulty": difficulty,
        "interview_type": interview_type,
    })

    return templates.TemplateResponse(
        request=request,
        name="start-interview.html",
        context={
            "user": user,
            "difficulty": difficulty,
            "interview_type": interview_type,
            "questions": public_questions,
            "quiz_token": quiz_token,
            "total_max_score": int(total_max),
        },
    )


# =========================
# RUN CODING SAMPLE TESTS API
# =========================

@app.post("/run-code")
async def run_code(request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"detail": "Authentication required"}, status_code=401)

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    quiz_token = body.get("quiz_token")
    question_number = body.get("question_number")
    code = str(body.get("code", ""))

    if not isinstance(quiz_token, str):
        raise HTTPException(status_code=400, detail="Missing quiz token")

    try:
        quiz = quiz_serializer.loads(quiz_token, max_age=7200)
    except (BadSignature, TypeError):
        raise HTTPException(status_code=400, detail="Invalid or expired quiz token")

    if quiz.get("user_id") != user.id:
        raise HTTPException(status_code=403, detail="Unauthorized session")

    interview_id = quiz.get("session_id")
    db = SessionLocal()
    try:
        interview = (
            db.query(InterviewSession)
            .filter(
                InterviewSession.id == interview_id,
                InterviewSession.user_id == user.id,
            )
            .first()
        )
        if interview is None:
            raise HTTPException(status_code=404, detail="Interview not found")

        target_q = next(
            (
                q
                for q in (interview.questions_json or [])
                if str(q.get("question_number")) == str(question_number)
                and q.get("type") == "coding"
            ),
            None,
        )
    finally:
        db.close()

    if target_q is None:
        raise HTTPException(status_code=404, detail="Coding question not found")

    sample_tests = (target_q.get("test_cases") or [])[:2]
    exec_result = execute_python_code(
        code=code,
        function_name=target_q.get("function_name", "solve"),
        test_cases=sample_tests,
    )
    return JSONResponse(exec_result)


def _build_results_context(user: User, interview: InterviewSession) -> dict:
    """Build template context for results.html from a persisted InterviewSession."""
    completed_dt = interview.completed_at or interview.created_at
    summary = interview.summary_json or {}
    return {
        "user": user,
        "session_id": interview.id,
        "results": interview.evaluations_json or [],
        "score": round(interview.score or 0.0, 2),
        "max_score": round(interview.max_score or 0.0, 2),
        "total": interview.total_questions or 0,
        "correct_answers": interview.correct_answers or 0,
        "mcq_score": round(interview.mcq_score or 0.0, 2),
        "mcq_max_score": round(interview.mcq_max_score or 0.0, 2),
        "theory_score": round(interview.theory_score or 0.0, 2),
        "theory_max_score": round(interview.theory_max_score or 0.0, 2),
        "coding_score": round(interview.coding_score or 0.0, 2),
        "coding_max_score": round(interview.coding_max_score or 0.0, 2),
        "percentage": round(interview.percentage or 0.0, 2),
        "difficulty": interview.difficulty,
        "interview_type": interview.interview_type,
        "completed_at": (
            completed_dt.strftime("%b %d, %Y at %I:%M %p")
            if completed_dt
            else ""
        ),
        "summary": {
            "performance_feedback": summary.get("performance_feedback", ""),
            "strengths": summary.get("strengths", []),
            "weaknesses": summary.get("weaknesses", []),
            "suggestions": summary.get("suggestions", []),
        },
    }


# =========================
# SUBMIT INTERVIEW API
# =========================

@app.post(
    "/submit-interview",
    response_class=HTMLResponse,
)
async def submit_interview(request: Request):
    user = get_current_user(request)

    if not user:
        return RedirectResponse(
            "/login",
            status_code=303,
        )

    form = await request.form()
    quiz_token = form.get("quiz_token")

    if not isinstance(quiz_token, str):
        raise HTTPException(
            status_code=400,
            detail="Missing quiz token",
        )

    try:
        quiz = quiz_serializer.loads(
            quiz_token,
            max_age=7200,
        )
    except (BadSignature, TypeError):
        raise HTTPException(
            status_code=400,
            detail="Invalid or expired quiz token",
        )

    if quiz.get("user_id") != user.id:
        raise HTTPException(
            status_code=403,
            detail="This interview belongs to another user",
        )

    interview_id = quiz.get("session_id")
    if not interview_id:
        raise HTTPException(
            status_code=400,
            detail="Invalid interview data",
        )

    db = SessionLocal()

    try:
        interview = db.query(InterviewSession).filter(
            InterviewSession.id == interview_id,
            InterviewSession.user_id == user.id,
        ).first()

        if interview is None:
            raise HTTPException(
                status_code=404,
                detail="Interview not found",
            )

        if interview.is_completed:
            return RedirectResponse(
                f"/history/{interview.id}",
                status_code=303,
            )

        questions = interview.questions_json or []
        if not questions:
            raise HTTPException(
                status_code=400,
                detail="Interview has no questions",
            )

        user_answers = {}
        for question in questions:
            number = question["question_number"]
            q_type = question.get("type", "mcq")
            raw_val = form.get(f"answer_{number}")
            if q_type == "mcq":
                user_answers[str(number)] = (
                    raw_val if raw_val in {"A", "B", "C", "D"} else None
                )
            else:
                user_answers[str(number)] = (
                    str(raw_val) if raw_val is not None else ""
                )

        evaluation = evaluate_interview(
            questions=questions,
            user_answers=user_answers,
            difficulty=interview.difficulty,
            interview_type=interview.interview_type,
        )

        interview.user_answers_json = user_answers
        interview.total_questions = evaluation["total_questions"]
        interview.correct_answers = evaluation["correct_answers"]
        interview.score = evaluation["score"]
        interview.max_score = evaluation["max_score"]
        interview.mcq_score = evaluation["mcq_score"]
        interview.mcq_max_score = evaluation["mcq_max_score"]
        interview.theory_score = evaluation["theory_score"]
        interview.theory_max_score = evaluation["theory_max_score"]
        interview.coding_score = evaluation["coding_score"]
        interview.coding_max_score = evaluation["coding_max_score"]
        interview.percentage = evaluation["percentage"]
        interview.evaluations_json = evaluation["evaluations"]
        interview.summary_json = evaluation["summary"]
        interview.is_completed = True
        interview.completed_at = datetime.utcnow()

        db.commit()
        db.refresh(interview)
        context = _build_results_context(user, interview)

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()

    return templates.TemplateResponse(
        request=request,
        name="results.html",
        context=context,
    )


# =========================
# INTERVIEW HISTORY DASHBOARD
# =========================

@app.get("/history", response_class=HTMLResponse)
def interview_history(request: Request):
    user = get_current_user(request)

    if not user:
        return RedirectResponse(
            "/login",
            status_code=303,
        )

    db = SessionLocal()
    try:
        completed_sessions = (
            db.query(InterviewSession)
            .filter(
                InterviewSession.user_id == user.id,
                InterviewSession.is_completed.is_(True),
            )
            .order_by(
                InterviewSession.completed_at.desc(),
                InterviewSession.id.desc(),
            )
            .all()
        )
    finally:
        db.close()

    total_attempts = len(completed_sessions)
    percentages = [round(s.percentage or 0.0, 2) for s in completed_sessions]
    average_percentage = round(sum(percentages) / total_attempts, 1) if total_attempts else 0.0
    best_percentage = round(max(percentages), 1) if total_attempts else 0.0
    latest_percentage = round(percentages[0], 1) if total_attempts else 0.0

    def _category_avg(score_attr: str, max_attr: str) -> float:
        ratios = [
            (getattr(s, score_attr) / getattr(s, max_attr)) * 100.0
            for s in completed_sessions
            if (getattr(s, max_attr) or 0) > 0
        ]
        return round(sum(ratios) / len(ratios), 1) if ratios else 0.0

    mcq_avg_pct = _category_avg("mcq_score", "mcq_max_score")
    theory_avg_pct = _category_avg("theory_score", "theory_max_score")
    coding_avg_pct = _category_avg("coding_score", "coding_max_score")

    sessions_view = []
    for idx, s in enumerate(completed_sessions):
        attempt_num = total_attempts - idx
        dt = s.completed_at or s.created_at
        sessions_view.append({
            "id": s.id,
            "attempt_number": attempt_num,
            "interview_type": s.interview_type,
            "difficulty": s.difficulty,
            "date_str": dt.strftime("%b %d, %Y") if dt else "",
            "time_str": dt.strftime("%I:%M %p") if dt else "",
            "total_questions": s.total_questions,
            "correct_answers": s.correct_answers,
            "score": round(s.score or 0.0, 2),
            "max_score": round(s.max_score or 0.0, 2),
            "mcq_score": round(s.mcq_score or 0.0, 2),
            "mcq_max_score": round(s.mcq_max_score or 0.0, 2),
            "theory_score": round(s.theory_score or 0.0, 2),
            "theory_max_score": round(s.theory_max_score or 0.0, 2),
            "coding_score": round(s.coding_score or 0.0, 2),
            "coding_max_score": round(s.coding_max_score or 0.0, 2),
            "percentage": round(s.percentage or 0.0, 1),
        })

    chart_points = list(reversed(sessions_view))

    return templates.TemplateResponse(
        request=request,
        name="history.html",
        context={
            "user": user,
            "sessions": sessions_view,
            "chart_points": chart_points,
            "total_attempts": total_attempts,
            "average_percentage": average_percentage,
            "best_percentage": best_percentage,
            "latest_percentage": latest_percentage,
            "mcq_avg_pct": mcq_avg_pct,
            "theory_avg_pct": theory_avg_pct,
            "coding_avg_pct": coding_avg_pct,
        },
    )


@app.get("/history/{session_id}", response_class=HTMLResponse)
def interview_history_detail(request: Request, session_id: int):
    user = get_current_user(request)

    if not user:
        return RedirectResponse(
            "/login",
            status_code=303,
        )

    db = SessionLocal()
    try:
        interview = (
            db.query(InterviewSession)
            .filter(
                InterviewSession.id == session_id,
                InterviewSession.user_id == user.id,
                InterviewSession.is_completed.is_(True),
            )
            .first()
        )
        if interview is None:
            raise HTTPException(
                status_code=404,
                detail="Interview record not found",
            )
        context = _build_results_context(user, interview)
    finally:
        db.close()

    return templates.TemplateResponse(
        request=request,
        name="results.html",
        context=context,
    )
