"""Questify: postgraduate-level quizzes, flashcards and lessons from course material."""
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor

import click
from dotenv import load_dotenv
from flask import Flask, Response, abort, redirect, render_template, request, session, url_for
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from flask_migrate import Migrate
from flask_wtf.csrf import CSRFError, CSRFProtect
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import accounts
import admin
import exporters
import extraction
import gemini
import generator
import mailer
import oauth
import turnstile
from models import ContactMessage, Flashcard, Lesson, Question, StudySet, User, db, delete_account, now
from ratelimit import RateLimiter

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODES = ("quiz", "flashcards", "both")
QUESTION_COUNTS = (5, 10, 15, 20)
CARD_COUNTS = (10, 20, 30)
CONTACT_TOPICS = ("general", "support", "feedback", "bug", "partnership")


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
HOSTED = accounts.is_hosted()
if os.getenv("VERCEL") and database_uri().startswith("sqlite:///questify"):
    raise RuntimeError(
        "No database is configured. Vercel's file system is read-only, so set DATABASE_URL "
        "to a hosted PostgreSQL database and run `flask --app app db upgrade` against it."
    )
app.config.update(
    SECRET_KEY=accounts.secret_key(app.instance_path),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=HOSTED,
    REMEMBER_COOKIE_HTTPONLY=True,
    REMEMBER_COOKIE_SAMESITE="Lax",
    REMEMBER_COOKIE_SECURE=HOSTED,
    REMEMBER_COOKIE_DURATION=timedelta(days=30),
    # The token lives as long as the session, so a page left open still submits.
    WTF_CSRF_TIME_LIMIT=None,
    SQLALCHEMY_DATABASE_URI=database_uri(),
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
    # The file limit is enforced precisely in extraction; this leaves room for form overhead.
    MAX_CONTENT_LENGTH=extraction.MAX_UPLOAD_BYTES + 1024 * 1024,
    MAX_FORM_MEMORY_SIZE=5 * 1024 * 1024,  # pasted text
)

# Behind a hosting proxy the client address is in X-Forwarded-For.
_hops = int(os.getenv("TRUSTED_PROXY_HOPS") or ("1" if HOSTED else "0"))
if _hops > 0:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=_hops, x_proto=_hops)

try:
    os.makedirs(app.instance_path, exist_ok=True)
except OSError:
    log.warning("The instance folder is not writable")

db.init_app(app)
migrate = Migrate(app, db, directory=os.path.join(BASE_DIR, "migrations"))
limiter = RateLimiter()  # generation
login_limiter = RateLimiter(limits=((10, 300), (50, 86400)))
signup_limiter = RateLimiter(limits=((5, 3600), (15, 86400)))
contact_limiter = RateLimiter(limits=((5, 3600), (20, 86400)))
csrf = CSRFProtect(app)
app.register_blueprint(admin.bp)
login_manager = LoginManager(app)


@login_manager.user_loader
def load_user(user_id):
    user = db.session.get(User, int(user_id)) if user_id.isdigit() else None
    return None if user is None or user.is_suspended else user


@login_manager.unauthorized_handler
def unauthorized():
    if request.endpoint == "create_lesson":  # its GET would not exist yet
        target = url_for("flashcards", token=request.view_args["token"])
    elif request.endpoint == "delete_set":
        target = url_for("library")
    else:
        target = request.full_path.rstrip("?")
    return redirect(url_for("login", next=target), code=303 if request.method == "POST" else 302)


# A global (not only context) so that imported template macros can read it too.
app.jinja_env.globals["max_upload_mb"] = extraction.MAX_UPLOAD_MB


@app.context_processor
def shared_values():
    return {"max_upload_mb": extraction.MAX_UPLOAD_MB}

RATE_MESSAGE = (
    "You have generated several sets recently. To keep the free service available to "
    "everyone, please wait a while and try again."
)

# ---------------------------------------------------------------------- helpers


def get_set(token):
    study_set = db.session.execute(db.select(StudySet).filter_by(token=token)).scalar_one_or_none()
    if study_set is None:
        abort(404)
    # Someone else's set is indistinguishable from a missing one.
    if study_set.user_id is not None and not (
        current_user.is_authenticated and current_user.id == study_set.user_id
    ):
        abort(404)
    return study_set


def upload_page(error=None, status=200, form=None):
    return (
        render_template(
            "upload.html", error=error, max_upload_mb=extraction.MAX_UPLOAD_MB, form=form or {}
        ),
        status,
    )


def client_address():
    return request.remote_addr or "unknown"


def rate_limited():
    """Limit generation by account and by address, so extra accounts do not help."""
    return not (limiter.allow(f"user:{current_user.id}") and limiter.allow(client_address()))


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


@app.route("/features/")
def features():
    return render_template("features.html")


@app.route("/how-it-works/")
def how_it_works():
    return render_template("how_it_works.html")


@app.route("/use-cases/")
def use_cases():
    return render_template("use_cases.html")


@app.route("/faq/")
def faq():
    return render_template("faq.html")


@app.route("/help/")
def help_centre():
    return render_template("help.html")


@app.route("/privacy/")
def privacy():
    return render_template("privacy.html")


@app.route("/terms/")
def terms():
    return render_template("terms.html")


def contact_page(error=None, status=200, form=None, sent=False):
    return render_template("contact.html", error=error, form=form or {}, sent=sent), status


@app.route("/contact/", methods=["GET", "POST"])
def contact():
    if request.method == "GET":
        form = {}
        if current_user.is_authenticated:
            form = {"name": current_user.name, "email": current_user.email}
        return contact_page(form=form, sent=request.args.get("sent") == "1")

    done = redirect(url_for("contact", sent=1), code=303)
    if request.form.get("website"):  # honeypot: only bots fill it; tell them nothing
        return done
    form = {key: request.form.get(key, "") for key in ("name", "email", "topic", "message")}
    name = accounts.clean_line(form["name"])
    email = form["email"].strip()
    message = form["message"].replace("\x00", "").replace("\r\n", "\n").strip()
    if not name or len(name) > 100:
        return contact_page("Enter your name (up to 100 characters).", 400, form)
    if not accounts.valid_email(email):
        return contact_page("Enter a valid email address so we can reply.", 400, form)
    if form["topic"] not in CONTACT_TOPICS:
        return contact_page("Choose a topic.", 400, form)
    if not 10 <= len(message) <= 5000:
        return contact_page("Write a message of 10 to 5000 characters.", 400, form)
    if not human():
        return contact_page(turnstile.MESSAGE, 400, form)
    if not contact_limiter.allow(client_address()):
        return contact_page("You have sent several messages. Please try again later.", 429, form)

    db.session.add(ContactMessage(name=name, email=email, topic=form["topic"], message=message))
    db.session.commit()
    mailer.send_contact(name, email, form["topic"], message)
    return done


@app.route("/creator/")
def creator():
    return render_template("creator.html")


@app.route("/mcqs/")
def mcqs():
    return redirect(url_for("upload"))


@app.route("/favicon.ico")
def favicon():
    # Browsers ask for this path even when the page names another icon.
    return app.send_static_file("images/favicon.ico")


@app.route("/healthz")
def healthz():
    return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}


# ---------------------------------------------------------------------- accounts


def sign_in(user, remember=False):
    session.clear()
    logout_user()  # drops any "remember me" cookie left by another account
    login_user(user, remember=remember)
    user.last_login_at = now()
    db.session.commit()


SUSPENDED = "This account is suspended. Contact us if you think this is a mistake."
SIGNUPS_CLOSED = "New accounts are not being accepted at the moment. Please try again later."
PAUSED = "Making new study material is paused for the moment. Please try again later."


# ---------------------------------------------------------------- Google and Apple sign-in

# A password hash that no password can match, for accounts made through a provider.
NO_PASSWORD = "!"


@app.context_processor
def social_sign_in():
    return {"oauth_providers": oauth.configured()}


def _redirect_uri(provider):
    return url_for("oauth_callback", provider=provider, _external=True)


def _login_failed(message, status=400):
    return render_template("login.html", error=message, form={}, next=None), status


@app.route("/auth/<provider>/")
def oauth_start(provider):
    if provider not in oauth.configured():
        abort(404)
    pending = {
        "provider": provider,
        "state": secrets.token_urlsafe(24),
        "nonce": secrets.token_urlsafe(24),
        "next": accounts.safe_next(request.args.get("next")),
    }
    session["oauth"] = pending
    return redirect(
        oauth.authorization_url(provider, _redirect_uri(provider), pending["state"], pending["nonce"])
    )


@app.route("/auth/<provider>/callback", methods=["GET", "POST"])
@csrf.exempt  # Apple posts from its own site; the `state` check below covers forgery.
def oauth_callback(provider):
    if provider not in oauth.configured():
        abort(404)
    if request.method == "POST":
        # A cross-site POST arrives without our SameSite=Lax cookie. Coming back
        # with a GET lets the browser send it.
        fields = {k: request.form[k] for k in ("code", "state", "error") if k in request.form}
        return redirect(url_for("oauth_callback", provider=provider, **fields), code=303)

    label = oauth.PROVIDERS[provider]["label"]
    failed = f"{label} sign-in did not complete. Please try again."
    pending = session.pop("oauth", None)
    code, state = request.args.get("code"), request.args.get("state") or ""
    if (
        not pending
        or pending["provider"] != provider
        or not secrets.compare_digest(pending["state"].encode(), state.encode())
        or not code
    ):
        return _login_failed(failed)
    if not login_limiter.allow(client_address()):
        return _login_failed("Too many attempts. Please wait a few minutes and try again.", 429)
    try:
        claims = oauth.fetch_claims(provider, code, _redirect_uri(provider), pending["nonce"])
    except oauth.OAuthError as exc:
        log.warning("%s sign-in failed: %s", label, exc)
        return _login_failed(failed)

    subject, email = str(claims["sub"]), str(claims["email"]).strip().lower()
    user = db.session.execute(
        db.select(User).filter_by(oauth_provider=provider, oauth_sub=subject)
    ).scalar_one_or_none()
    if user is None:
        if not accounts.valid_email(email):
            return _login_failed(failed)
        user = db.session.execute(db.select(User).filter_by(email=email)).scalar_one_or_none()
        if user is not None and user.password_hash != NO_PASSWORD:
            # Sign-up does not verify addresses, so whoever made this account may
            # not own the email. Link only after they prove they know its password.
            session["link"] = {"provider": provider, "sub": subject, "email": email}
            return _login_failed(
                f"You already have an account with this email. Log in with your password once "
                f"to connect {label}."
            )
        if user is None and not admin.signups_open():
            return _login_failed(SIGNUPS_CLOSED, 403)
        if user is None:
            name = accounts.clean_line(str(claims.get("name") or email.split("@")[0]))[:100]
            user = User(name=name, email=email, password_hash=NO_PASSWORD,
                        oauth_provider=provider, oauth_sub=subject)
            db.session.add(user)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                return _login_failed(failed)
    if user.is_suspended:
        return _login_failed(SUSPENDED, 403)
    sign_in(user)
    return redirect(pending["next"] or url_for("library"), code=303)


@app.route("/signup/", methods=["GET", "POST"])
def signup():
    if current_user.is_authenticated:
        return redirect(url_for("library"))
    next_path = accounts.safe_next(request.values.get("next"))

    def page(error=None, status=200, form=None):
        return render_template("signup.html", error=error, form=form or {}, next=next_path), status

    if not admin.signups_open():
        return page(SIGNUPS_CLOSED, 403)
    if request.method == "GET":
        return page()
    name = accounts.clean_line(request.form.get("name"))
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    profile = accounts.read_profile(request.form)
    accepted = request.form.get("accept_terms")
    form = {"name": name, "email": email, "accept_terms": accepted, **profile}
    error = accounts.check_signup(name, email, password)
    if not error:
        error = accounts.check_new_password(password, request.form.get("password_confirm") or "")
    if not error and profile["study_level"] not in accounts.STUDY_LEVELS:
        error = "Choose your level of study."
    if not error and not accepted:
        error = "Accept the terms of use to create an account."
    if error:
        return page(error, 400, form)
    if not human():
        return page(turnstile.MESSAGE, 400, form)
    if not signup_limiter.allow(client_address()):
        return page("Too many sign-up attempts. Please try again later.", 429, form)

    taken = "An account with that email already exists. Log in instead."
    if db.session.execute(db.select(User.id).filter_by(email=email)).first():
        return page(taken, 400, form)
    user = User(name=name, email=email, password_hash=accounts.hash_password(password),
                **{k: v or None for k, v in profile.items()})
    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return page(taken, 400, form)
    sign_in(user)
    return redirect(next_path or url_for("upload"), code=303)


@app.route("/login/", methods=["GET", "POST"])
def login():
    next_path = accounts.safe_next(request.values.get("next"))
    if current_user.is_authenticated and request.method == "GET":
        return redirect(next_path or url_for("library"))

    def page(error=None, status=200, form=None):
        return render_template("login.html", error=error, form=form or {}, next=next_path), status

    if request.method == "GET":
        return page()
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    form = {"email": email, "remember": request.form.get("remember")}
    if not login_limiter.allow(client_address()):
        return page("Too many attempts. Please wait a few minutes and try again.", 429, form)
    if not human():
        return page(turnstile.MESSAGE, 400, form)
    user = None
    if accounts.valid_email(email):
        user = db.session.execute(db.select(User).filter_by(email=email)).scalar_one_or_none()
    if not accounts.password_matches(user, password):
        return page("Wrong email or password.", 401, form)
    if user.is_suspended:  # said only to someone who knows the password
        return page(SUSPENDED, 403, form)
    link = session.get("link")
    if link and link["email"] == user.email and not user.oauth_sub:
        user.oauth_provider, user.oauth_sub = link["provider"], link["sub"]
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
    sign_in(user, remember=bool(request.form.get("remember")))
    return redirect(next_path or url_for("library"), code=303)


@app.route("/logout/", methods=["POST"])
def logout():
    session.clear()
    logout_user()
    return redirect(url_for("home"), code=303)


# ------------------------------------------------------------------------------ account


@app.context_processor
def bot_check():
    return {"turnstile_site_key": turnstile.site_key()}


def human():
    return turnstile.passed(request.form.get("cf-turnstile-response"), client_address())


# Read on every request, so the footer moves to the new year without a redeploy.
@app.context_processor
def copyright_year():
    return {"current_year": datetime.now(timezone.utc).year}


@app.context_processor
def study_levels():
    return {"study_levels": accounts.STUDY_LEVELS}


def _account_page(error=None, status=200):
    return render_template(
        "account.html",
        error=error,
        saved=request.args.get("saved"),
        has_password=current_user.password_hash != NO_PASSWORD,
    ), status


@app.route("/account/", methods=["GET", "POST"])
@login_required
def account():
    if request.method == "GET":
        return _account_page()
    action = request.form.get("action")
    has_password = current_user.password_hash != NO_PASSWORD

    if action == "profile":
        name = accounts.clean_line(request.form.get("name"))
        profile = accounts.read_profile(request.form)
        if not name or len(name) > 100:
            return _account_page("Enter your name (up to 100 characters).", 400)
        if profile["study_level"] and profile["study_level"] not in accounts.STUDY_LEVELS:
            return _account_page("Choose a level from the list.", 400)
        current_user.name = name
        for key, value in profile.items():
            setattr(current_user, key, value or None)
        db.session.commit()
        return redirect(url_for("account", saved="profile"), code=303)

    if action not in ("password", "delete"):
        abort(400)
    if not login_limiter.allow(client_address()):
        return _account_page("Too many attempts. Please wait a few minutes and try again.", 429)
    if has_password and not accounts.password_matches(current_user, request.form.get("current_password") or ""):
        return _account_page("Your current password is not right.", 401)

    if action == "password":
        password = request.form.get("password") or ""
        error = accounts.check_new_password(password, request.form.get("password_confirm") or "")
        if error:
            return _account_page(error, 400)
        current_user.password_hash = accounts.hash_password(password)
        db.session.commit()
        return redirect(url_for("account", saved="password"), code=303)

    # Delete. Accounts without a password confirm by typing their email instead.
    if not has_password and (request.form.get("confirm_email") or "").strip().lower() != current_user.email:
        return _account_page("Type your email address exactly to confirm.", 400)
    user = db.session.get(User, current_user.id)
    session.clear()
    logout_user()
    delete_account(user)
    return redirect(url_for("home"), code=303)


# ---------------------------------------------------------------------- library and exports


def _counts(model, set_ids):
    query = db.select(model.set_id, db.func.count()).where(model.set_id.in_(set_ids)).group_by(model.set_id)
    return dict(db.session.execute(query).all())


@app.route("/library/")
@login_required
def library():
    owned = db.session.execute(
        db.select(StudySet)
        .filter_by(user_id=current_user.id)
        .order_by(StudySet.created_at.desc(), StudySet.id.desc())
    ).scalars().all()
    ids = [s.id for s in owned]
    question_counts, card_counts = _counts(Question, ids), _counts(Flashcard, ids)
    with_lesson = set(
        db.session.execute(db.select(Lesson.set_id).where(Lesson.set_id.in_(ids))).scalars()
    )
    sets = [
        {
            "token": s.token,
            "title": s.title,
            "difficulty": s.difficulty,
            "created_at": s.created_at,
            "has_quiz": question_counts.get(s.id, 0) > 0,
            "has_cards": card_counts.get(s.id, 0) > 0,
            "has_lesson": s.id in with_lesson,
            "question_count": question_counts.get(s.id, 0),
            "card_count": card_counts.get(s.id, 0),
        }
        for s in owned
    ]
    return render_template("library.html", sets=sets)


@app.route("/set/<token>/delete/", methods=["POST"])
@login_required
def delete_set(token):
    study_set = get_set(token)
    if study_set.user_id != current_user.id:  # ownerless sets cannot be deleted
        abort(404)
    db.session.delete(study_set)
    db.session.commit()
    return redirect(url_for("library"), code=303)


@app.route("/set/<token>/export/<fmt>/")
@login_required
def export(token, fmt):
    if fmt not in exporters.FORMATS:
        abort(404)
    study_set = get_set(token)
    build, needs, suffix, mimetype = exporters.FORMATS[fmt]
    items = [item.as_dict() for item in getattr(study_set, needs)]
    if not items:
        abort(404)
    name = exporters.filename(study_set.title, suffix)
    return Response(
        build(study_set, items),
        mimetype=mimetype,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ---------------------------------------------------------------------- generation


@app.route("/upload/", methods=["GET", "POST"])
@login_required
def upload():
    if request.method == "GET":
        return upload_page()

    form = request.form.to_dict()
    if not admin.generation_enabled():
        return upload_page(PAUSED, 503, form)
    if not human():
        return upload_page(turnstile.MESSAGE, 400, form)
    try:
        mode = parse_choice("mode", MODES, "both")
        num_questions = parse_choice("num_questions", QUESTION_COUNTS, 10)
        num_cards = parse_choice("num_cards", CARD_COUNTS, 20)
        difficulty = parse_choice("difficulty", generator.CHOICES, "medium")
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
        user_id=current_user.id,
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
@login_required
def create_lesson(token):
    study_set = get_set(token)
    if not study_set.has_cards:
        abort(404)
    target = url_for("lesson", token=token)
    if study_set.has_lesson:
        return redirect(target, code=303)

    if not admin.generation_enabled():
        return flashcards_page(study_set, PAUSED, 503)

    try:
        gemini.require_api_key()
        if rate_limited():
            return flashcards_page(study_set, RATE_MESSAGE, 429)
        data = generator.generate_lesson(
            [c.as_dict() for c in study_set.cards], study_set.difficulty, generator.new_deadline()
        )
    except gemini.GeminiError as exc:
        return flashcards_page(study_set, exc.message, exc.status)

    # The set may have been deleted while the lesson was being written. SQLite would
    # keep the orphan and could later hand it to another set that reuses the id.
    if db.session.execute(db.select(StudySet.id).filter_by(token=token)).first() is None:
        abort(404)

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
        # Keep set URLs out of other sites' referrer logs and out of search engines.
        # "same-origin" rather than "no-referrer": the CSRF check needs it on HTTPS.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    # Personal pages and pages carrying a CSRF token must not be cached and shared.
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "private, no-store"
    return response


ERROR_MESSAGES = {
    404: "That page does not exist.",
    413: f"That upload is too large. The limit is {extraction.MAX_UPLOAD_MB} MB.",
    429: RATE_MESSAGE,
    500: "Something went wrong on our side. Please try again.",
}


def error_page(code):
    return render_template("error.html", code=code, message=ERROR_MESSAGES[code]), code


@app.errorhandler(CSRFError)
def csrf_failed(exc):
    return (
        render_template(
            "error.html", code=400,
            message="This form expired or could not be verified. Go back, reload the page and try again.",
        ),
        400,
    )


@app.cli.command("messages")
@click.option("--limit", default=50, show_default=True, help="How many of the newest to show.")
def list_messages(limit):
    """List contact form messages, newest first."""
    rows = db.session.execute(
        db.select(ContactMessage).order_by(ContactMessage.id.desc()).limit(limit)
    ).scalars().all()
    if not rows:
        click.echo("No messages.")
    for row in rows:
        click.echo(f"#{row.id}  {row.created_at:%Y-%m-%d %H:%M} UTC  [{row.topic}]")
        click.echo(f"From: {accounts.clean_line(row.name)} <{accounts.clean_line(row.email)}>")
        # Strip control characters so a message cannot send escape codes to the terminal.
        click.echo("".join(c for c in row.message if c.isprintable() or c in "\n\t"))
        click.echo("-" * 60)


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
