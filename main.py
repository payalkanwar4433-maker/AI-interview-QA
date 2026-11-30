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
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, User, InterviewSession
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

Base.metadata.create_all(bind=engine)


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
TOKEN_MINUTES = 30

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
    """Read the most recently modified readable resume for a user."""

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
        return extract_resume_text(latest_file)
    except (ValueError, OSError):
        return None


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

    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "user": user,
            "uploaded": (
                request.query_params.get("uploaded") == "1"
            ),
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

    # This call uses the current function signature in test_groq.py.
    # It generates questions from interview type and difficulty.
    # To use resume_text for personalized questions, update
    # test_groq.py to accept a resume_text argument.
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

    for index, question in enumerate(questions, start=1):
        if not isinstance(question, dict):
            raise HTTPException(
                status_code=502,
                detail="Invalid question format",
            )

        required_fields = {
            "question_number",
            "question",
            "options",
            "answer",
        }

        if not required_fields.issubset(question.keys()):
            raise HTTPException(
                status_code=502,
                detail="A question is missing required fields",
            )

        number = str(question["question_number"])
        options = question["options"]
        answer = question["answer"]

        if not isinstance(options, dict) or set(options) != {
            "A", "B", "C", "D"
        }:
            raise HTTPException(
                status_code=502,
                detail="Each question must have options A, B, C and D",
            )

        if answer not in {"A", "B", "C", "D"}:
            raise HTTPException(
                status_code=502,
                detail="Invalid correct answer",
            )

        # Do not send correct answers to the browser before submission.
        public_question = {
            "question_number": question["question_number"],
            "question": question["question"],
            "options": options,
        }

        public_questions.append(public_question)

        questions_data.append({
            "question_number": question["question_number"],
            "question": question["question"],
        })

        options_data[number] = options
        answers_data[number] = answer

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

    # The signed token contains the correct answers for server-side
    # checking. The HTML only receives public_questions.
    quiz_token = quiz_serializer.dumps({
        "user_id": user.id,
        "session_id": interview_id,
        "questions": questions,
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
        },
    )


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
            max_age=3600,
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

    questions = quiz.get("questions", [])
    interview_id = quiz.get("session_id")

    if not questions or not interview_id:
        raise HTTPException(
            status_code=400,
            detail="Invalid interview data",
        )

    user_answers = {}
    results = []
    score = 0
    print(questions)
    for question in questions:
        number = question["question_number"]
        selected = form.get(f"answer_{number}")

        if selected not in {"A", "B", "C", "D"}:
            selected = None

        correct = question["answer"]
        is_correct = selected == correct

        if is_correct:
            score += 1

        user_answers[str(number)] = selected

        results.append({
            "question_number": number,
            "question": question["question"],
            "options": question["options"],
            "selected_answer": selected,
            "correct_answer": correct,
            "is_correct": is_correct,
            "explanation": question.get("explanation", ""),
        })

    total = len(questions)
    percentage = round(
        score * 100 / total,
        2,
    ) if total else 0

    # Update only the interview belonging to this user.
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

        interview.user_answers_json = user_answers
        db.commit()

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()

    return templates.TemplateResponse(
        request=request,
        name="results.html",
        context={
            "user": user,
            "results": results,
            "score": score,
            "total": total,
            "percentage": percentage,
            "difficulty": quiz.get("difficulty", ""),
            "interview_type": quiz.get("interview_type", ""),
        },
    )
