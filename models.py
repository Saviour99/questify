import secrets
from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _token():
    return secrets.token_urlsafe(16)


class QA(db.Model):
    """Legacy table from the first version. Kept so its data is left alone."""

    __tablename__ = "qa_table"
    source_file_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    file_name = db.Column(db.String(100), nullable=False)
    question_id = db.Column(db.Integer, nullable=False)
    question = db.Column(db.String(9000), nullable=False)
    option_a = db.Column(db.String(400), nullable=False)
    option_b = db.Column(db.String(400), nullable=False)
    option_c = db.Column(db.String(400), nullable=False)
    option_d = db.Column(db.String(400), nullable=False)
    answer = db.Column(db.String(400), nullable=False)
    timestamp = db.Column(db.String(50), nullable=False)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(254), nullable=False, unique=True, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=_now)
    # Profile details; empty for older accounts and Google or Apple sign-ups.
    study_level = db.Column(db.String(20))
    institution = db.Column(db.String(150))
    field_of_study = db.Column(db.String(150))
    country = db.Column(db.String(80))
    # Set once the account is linked to Google or Apple.
    oauth_provider = db.Column(db.String(10))
    oauth_sub = db.Column(db.String(255))

    __table_args__ = (db.UniqueConstraint("oauth_provider", "oauth_sub", name="uq_users_oauth"),)


class ContactMessage(db.Model):
    __tablename__ = "contact_messages"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(254), nullable=False)
    topic = db.Column(db.String(20), nullable=False)
    message = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=_now)


class StudySet(db.Model):
    __tablename__ = "study_sets"
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(64), nullable=False, unique=True, index=True, default=_token)
    title = db.Column(db.String(200), nullable=False)
    filename = db.Column(db.String(255))
    difficulty = db.Column(db.String(10), nullable=False)
    notice = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, nullable=False, default=_now)
    # Null only for sets made before accounts existed.
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE", name="fk_study_sets_user_id"),
        index=True,
    )

    questions = db.relationship(
        "Question", order_by="Question.number", cascade="all, delete-orphan"
    )
    cards = db.relationship(
        "Flashcard", order_by="Flashcard.number", cascade="all, delete-orphan"
    )
    lesson = db.relationship("Lesson", uselist=False, cascade="all, delete-orphan")

    @property
    def has_quiz(self):
        return bool(self.questions)

    @property
    def has_cards(self):
        return bool(self.cards)

    @property
    def has_lesson(self):
        return self.lesson is not None


class Question(db.Model):
    __tablename__ = "questions"
    id = db.Column(db.Integer, primary_key=True)
    set_id = db.Column(db.Integer, db.ForeignKey("study_sets.id", ondelete="CASCADE"), nullable=False, index=True)
    number = db.Column(db.Integer, nullable=False)
    data = db.Column(db.JSON, nullable=False)

    def as_dict(self):
        return {**self.data, "number": self.number}


class Flashcard(db.Model):
    __tablename__ = "flashcards"
    id = db.Column(db.Integer, primary_key=True)
    set_id = db.Column(db.Integer, db.ForeignKey("study_sets.id", ondelete="CASCADE"), nullable=False, index=True)
    number = db.Column(db.Integer, nullable=False)
    data = db.Column(db.JSON, nullable=False)

    def as_dict(self):
        return dict(self.data)


class Lesson(db.Model):
    __tablename__ = "lessons"
    id = db.Column(db.Integer, primary_key=True)
    set_id = db.Column(
        db.Integer, db.ForeignKey("study_sets.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    data = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=_now)
