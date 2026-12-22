"""Questify: postgraduate-level quizzes, flashcards and lessons from course material."""
import logging
import os
from concurrent.futures import ThreadPoolExecutor
import secrets

from dotenv import load_dotenv
from flask import Flask, abort, redirect, render_template, request, url_for
from flask_migrate import Migrate
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import extraction
import gemini
import generator
from models import Flashcard, Lesson, Question, StudySet, db
from ratelimit import RateLimiter

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODES = ("quiz", "flashcards", "both")
QUESTION_COUNTS = (5, 10, 15, 20)
CARD_COUNTS = (10, 20, 30)


def database_uri():
    url = (os.getenv("DATABASE_URL") or "").strip()
    if url:
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix):]
        return url
    if os.getenv("DB_NAME"):
        return URL.create(
            "mysql+mysqlconnector",
            username=os.getenv("DB_USERNAME"),
            password=os.getenv("DB_PASSWORD"),
            host=os.getenv("DB_HOST") or "localhost",
            port=int(os.getenv("DB_PORT") or 3306),
            database=os.getenv("DB_NAME"),
        ).render_as_string(hide_password=False)
    return "sqlite:///questify.db"  # relative to the instance folder


app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY") or secrets.token_hex(32),
    SQLALCHEMY_DATABASE_URI=database_uri(),
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
    # The file limit is enforced precisely in extraction; this leaves room for form overhead.
    MAX_CONTENT_LENGTH=extraction.MAX_UPLOAD_BYTES + 1024 * 1024,
    MAX_FORM_MEMORY_SIZE=5 * 1024 * 1024,  # pasted text
)

# Behind a hosting proxy the client address is in X-Forwarded-For.
_hops = int(os.getenv("TRUSTED_PROXY_HOPS") or (
    "1" if any(os.getenv(v) for v in ("RAILWAY_ENVIRONMENT", "RENDER", "VERCEL")) else "0"
))
if _hops > 0:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=_hops, x_proto=_hops)

try:
    os.makedirs(app.instance_path, exist_ok=True)
except OSError:
    log.warning("The instance folder is not writable")

db.init_app(app)
migrate = Migrate(app, db, directory=os.path.join(BASE_DIR, "migrations"))
limiter = RateLimiter()

RATE_MESSAGE = (
    "You have generated several sets recently. To keep the free service available to "
    "everyone, please wait a while and try again."
)

# ---------------------------------------------------------------------- helpers


def get_set(token):
    study_set = db.session.execute(db.select(StudySet).filter_by(token=token)).scalar_one_or_none()
    if study_set is None:
        abort(404)
    return study_set


def upload_page(error=None, status=200, form=None):
    return (
        render_template(
            "upload.html", error=error, max_upload_mb=extraction.MAX_UPLOAD_MB, form=form or {}
        ),
        status,
    )


def rate_limited():
    return not limiter.allow(request.remote_addr or "unknown")


def parse_choice(name, allowed, default):
    raw = (request.form.get(name) or "").strip()
    if not raw:
        return default
    for value in allowed:
        if raw == str(value):
            return value
    raise ValueError(f"Invalid value for {name.replace('_', ' ')}.")


def flashcards_page(study_set, error=None, status=200):
    return (
        render_template(
            "flashcards.html",
            study_set=study_set,
            cards=[card.as_dict() for card in study_set.cards],
            error=error,
        ),
        status,
    )


# ---------------------------------------------------------------------- pages


@app.route("/")
@app.route("/home/")
def home():
    return render_template("index.html")


@app.route("/about/")
def about():
    return render_template("about.html")


@app.route("/contact/")
def contact():
    return render_template("contact.html")


@app.route("/creator/")
def creator():
    return render_template("creator.html")


@app.route("/admin/")
def admin():
    return redirect(url_for("creator"))


@app.route("/mcqs/")
def mcqs():
    return redirect(url_for("upload"))


@app.route("/healthz")
def healthz():
    return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}


# ---------------------------------------------------------------------- generation


@app.route("/upload/", methods=["GET", "POST"])
def upload():
    if request.method == "GET":
        return upload_page()

    form = request.form.to_dict()
    try:
        mode = parse_choice("mode", MODES, "both")
        num_questions = parse_choice("num_questions", QUESTION_COUNTS, 10)
        num_cards = parse_choice("num_cards", CARD_COUNTS, 20)
        difficulty = parse_choice("difficulty", tuple(generator.LEVELS), "masters")
    except ValueError as exc:
        return upload_page(str(exc), 400, form)

    file = request.files.get("file")
    try:
        if file and file.filename:
            material = extraction.from_upload(file)
        elif (request.form.get("text") or "").strip():
            material = extraction.from_text(request.form["text"])
        else:
            return upload_page("Choose a file or paste some text first.", 400, form)
    except extraction.ExtractionError as exc:
        return upload_page(exc.message, 400, form)

    try:
        gemini.require_api_key()
    except gemini.GeminiError as exc:
        return upload_page(exc.message, exc.status, form)
    if rate_limited():
        return upload_page(RATE_MESSAGE, 429, form)

    questions, cards, title, notices = [], [], None, [material.notice]
    failure = None
    deadline = generator.new_deadline()

    # The two requests are independent, so run them side by side to halve the wait.
    with ThreadPoolExecutor(max_workers=2) as pool:
        quiz_job = card_job = None
        if mode in ("quiz", "both"):
            quiz_job = pool.submit(
                generator.generate_questions, material, num_questions, difficulty, deadline
            )
        if mode in ("flashcards", "both"):
            card_job = pool.submit(generator.generate_cards, material, num_cards, difficulty, deadline)

    if quiz_job:
        try:
            questions, title = quiz_job.result()
            if len(questions) < num_questions:
                notices.append(
                    f"Only {len(questions)} of {num_questions} questions passed the quality checks."
                )
        except gemini.GeminiError as exc:
            failure = exc
            notices.append(f"The quiz could not be generated. {exc.message}")

    if card_job:
        try:
            cards, card_title = card_job.result()
            title = title or card_title
            if len(cards) < num_cards:
                notices.append(f"Only {len(cards)} of {num_cards} flashcards passed the quality checks.")
        except gemini.GeminiError as exc:
            failure = exc
            notices.append(f"Flashcards could not be generated. {exc.message}")

    if not questions and not cards:
        return upload_page(failure.message, failure.status, form)

    fallback_title = os.path.splitext(material.filename)[0] if material.filename else None
    study_set = StudySet(
        title=(title or fallback_title or "Study set")[:200],
        filename=material.filename,
        difficulty=difficulty,
        notice=" ".join(n for n in notices if n)[:500] or None,
    )
    study_set.questions = [Question(number=i, data=q) for i, q in enumerate(questions, 1)]
    study_set.cards = [Flashcard(number=i, data=c) for i, c in enumerate(cards, 1)]
    db.session.add(study_set)
    db.session.commit()

    endpoint = "quiz" if questions else "flashcards"
    return redirect(url_for(endpoint, token=study_set.token), code=303)


@app.route("/set/<token>/quiz/")
def quiz(token):
    study_set = get_set(token)
    if not study_set.has_quiz:
        abort(404)
    return render_template(
        "quiz.html", study_set=study_set, questions=[q.as_dict() for q in study_set.questions]
    )


@app.route("/set/<token>/flashcards/")
def flashcards(token):
    study_set = get_set(token)
    if not study_set.has_cards:
        abort(404)
    return flashcards_page(study_set)


@app.route("/set/<token>/lesson/")
def lesson(token):
    study_set = get_set(token)
    if not study_set.has_lesson:
        abort(404)
    return render_template("lesson.html", study_set=study_set, lesson=study_set.lesson.data)


@app.route("/set/<token>/lesson/", methods=["POST"])
def create_lesson(token):
    study_set = get_set(token)
    if not study_set.has_cards:
        abort(404)
    target = url_for("lesson", token=token)
    if study_set.has_lesson:
        return redirect(target, code=303)

    try:
        gemini.require_api_key()
        if rate_limited():
            return flashcards_page(study_set, RATE_MESSAGE, 429)
        data = generator.generate_lesson(
            [c.as_dict() for c in study_set.cards], study_set.difficulty, generator.new_deadline()
        )
    except gemini.GeminiError as exc:
        return flashcards_page(study_set, exc.message, exc.status)

    study_set.lesson = Lesson(data=data)
    try:
        db.session.commit()
    except IntegrityError:  # another request created it first
        db.session.rollback()
    return redirect(target, code=303)


# ---------------------------------------------------------------------- errors and headers


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.path.startswith("/set/"):
        # The URL is the only key to a study set: keep it out of referrers and search engines.
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


ERROR_MESSAGES = {
    404: "That page does not exist.",
    413: f"That upload is too large. The limit is {extraction.MAX_UPLOAD_MB} MB.",
    429: RATE_MESSAGE,
    500: "Something went wrong on our side. Please try again.",
}


def error_page(code):
    return render_template("error.html", code=code, message=ERROR_MESSAGES[code]), code


for _code in (404, 413, 429):
    app.register_error_handler(_code, lambda exc: error_page(exc.code))


@app.errorhandler(Exception)
def unhandled(exc):
    if isinstance(exc, HTTPException):
        return exc
    # Log the type and location only: exception messages can carry user content or SQL values.
    frame = exc.__traceback__
    while frame and frame.tb_next:
        frame = frame.tb_next
    where = f"{os.path.basename(frame.tb_frame.f_code.co_filename)}:{frame.tb_lineno}" if frame else "?"
    log.error("Unhandled %s at %s", type(exc).__name__, where)
    if isinstance(exc, SQLAlchemyError):
        db.session.rollback()
    return error_page(500)


if __name__ == "__main__":
    from flask_migrate import upgrade

    with app.app_context():
        upgrade()
    app.run(port=int(os.getenv("PORT") or 8000), debug=os.getenv("FLASK_DEBUG") == "1")
