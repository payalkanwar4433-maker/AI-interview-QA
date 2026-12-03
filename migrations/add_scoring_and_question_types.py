"""Database migration to add multi-type scoring, evaluation, and history columns."""

import os
from datetime import datetime

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from models import Base, InterviewSession


def _column_definitions(dialect_name: str) -> list[tuple[str, str]]:
    """Return (column_name, SQL column definition) pairs for ALTER TABLE."""
    json_type = "JSON" if dialect_name == "sqlite" else "JSONB"
    bool_default = "0" if dialect_name == "sqlite" else "FALSE"
    dt_type = "DATETIME" if dialect_name == "sqlite" else "TIMESTAMP"
    float_type = "FLOAT" if dialect_name == "sqlite" else "DOUBLE PRECISION"

    return [
        ("total_questions", "INTEGER NOT NULL DEFAULT 0"),
        ("correct_answers", "INTEGER NOT NULL DEFAULT 0"),
        ("score", f"{float_type} NOT NULL DEFAULT 0.0"),
        ("max_score", f"{float_type} NOT NULL DEFAULT 0.0"),
        ("mcq_score", f"{float_type} NOT NULL DEFAULT 0.0"),
        ("mcq_max_score", f"{float_type} NOT NULL DEFAULT 0.0"),
        ("theory_score", f"{float_type} NOT NULL DEFAULT 0.0"),
        ("theory_max_score", f"{float_type} NOT NULL DEFAULT 0.0"),
        ("coding_score", f"{float_type} NOT NULL DEFAULT 0.0"),
        ("coding_max_score", f"{float_type} NOT NULL DEFAULT 0.0"),
        ("percentage", f"{float_type} NOT NULL DEFAULT 0.0"),
        ("evaluations_json", f"{json_type} NOT NULL DEFAULT '[]'"),
        ("summary_json", f"{json_type} NOT NULL DEFAULT '{{}}'"),
        ("is_completed", f"BOOLEAN NOT NULL DEFAULT {bool_default}"),
        ("completed_at", f"{dt_type} NULL"),
    ]


def _backfill_legacy_sessions(engine) -> None:
    """Populate score fields for legacy MCQ interviews that already have user answers."""
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    try:
        legacy_rows = (
            db.query(InterviewSession)
            .filter(InterviewSession.is_completed.is_(False))
            .all()
        )
        updated = False
        for session in legacy_rows:
            user_answers = session.user_answers_json or {}
            questions = session.questions_json or []
            if not user_answers or not questions:
                continue

            options_map = session.options_json or {}
            answers_map = session.answers_json or {}
            evaluations = []
            correct_count = 0

            for q in questions:
                q_num = str(q.get("question_number", ""))
                selected = user_answers.get(q_num)
                correct = answers_map.get(q_num)
                is_correct = selected is not None and selected == correct
                if is_correct:
                    correct_count += 1
                evaluations.append(
                    {
                        "question_number": q.get("question_number"),
                        "type": q.get("type", "mcq"),
                        "question": q.get("question", ""),
                        "options": options_map.get(q_num, {}),
                        "selected_answer": selected,
                        "correct_answer": correct,
                        "is_correct": is_correct,
                        "marks": 1.0 if is_correct else 0.0,
                        "max_marks": 1.0,
                        "feedback": q.get("explanation", ""),
                    }
                )

            total = len(questions)
            pct = round((correct_count * 100.0 / total), 2) if total else 0.0
            session.total_questions = total
            session.correct_answers = correct_count
            session.score = float(correct_count)
            session.max_score = float(total)
            session.mcq_score = float(correct_count)
            session.mcq_max_score = float(total)
            session.theory_score = 0.0
            session.theory_max_score = 0.0
            session.coding_score = 0.0
            session.coding_max_score = 0.0
            session.percentage = pct
            session.evaluations_json = evaluations
            session.summary_json = {
                "performance_feedback": (
                    f"Completed legacy MCQ interview with {correct_count}/{total} "
                    f"({pct}%) correct answers."
                ),
                "strengths": ["Completed MCQ assessment"],
                "weaknesses": [],
                "suggestions": [
                    "Take a new interview to receive Theory and Coding evaluations."
                ],
            }
            session.is_completed = True
            session.completed_at = session.created_at or datetime.utcnow()
            updated = True

        if updated:
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def ensure_schema_updated(engine) -> None:
    """Create missing tables/columns safely and backfill completed legacy rows."""
    Base.metadata.create_all(bind=engine)
    inspector = inspect(engine)
    if "interview_sessions" not in inspector.get_table_names():
        return

    existing_columns = {
        col["name"] for col in inspector.get_columns("interview_sessions")
    }
    dialect_name = engine.dialect.name
    missing = [
        (name, ddl)
        for name, ddl in _column_definitions(dialect_name)
        if name not in existing_columns
    ]

    if missing:
        with engine.begin() as conn:
            for col_name, ddl in missing:
                conn.execute(
                    text(f"ALTER TABLE interview_sessions ADD COLUMN {col_name} {ddl}")
                )

    _backfill_legacy_sessions(engine)


if __name__ == "__main__":
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    db_url = os.getenv("DATABASE_URL") or f"sqlite:///{os.path.join(base_dir, 'users.db')}"
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)
    eng = create_engine(db_url)
    ensure_schema_updated(eng)
    print("Schema migration verified successfully.")
