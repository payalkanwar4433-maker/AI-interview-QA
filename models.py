
from datetime import datetime

from sqlalchemy import (
    Column,
    Integer,
    String,
    DateTime,
    ForeignKey,
    JSON,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    email = Column(String, unique=True, index=True, nullable=False)
    password = Column(String, nullable=False)


class InterviewSession(Base):
    __tablename__ = "interview_sessions"

    id = Column(Integer, primary_key=True, index=True)

    user_id = Column(
        Integer,
        ForeignKey("users.id"),
        nullable=False,
        unique=True,
        index=True,
    )

    difficulty = Column(String, nullable=False)
    interview_type = Column(String, nullable=False)

    questions_json = Column(JSON, nullable=False, default=list)
    options_json = Column(JSON, nullable=False, default=dict)
    answers_json = Column(JSON, nullable=False, default=dict)
    user_answers_json = Column(JSON, nullable=False, default=dict)

    created_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
    )
