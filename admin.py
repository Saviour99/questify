"""The admin dashboard, under /admin/.

Admins are made only from the command line (`flask --app app make-admin EMAIL`):
sign-up does not verify addresses, so an email address alone proves nothing.
They see accounts, set titles and counts, never the content of study material.
"""
import os
import secrets
import time
from datetime import timedelta

import click
from flask import Blueprint, Response, abort, current_app, has_app_context, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import SQLAlchemyError

import accounts
import exporters
import gemini
import mailer
import oauth
import turnstile
from models import (
    AdminAction, ContactMessage, Flashcard, Lesson, Question, Setting, StudySet, User,
    delete_account, db, now,
)

bp = Blueprint("admin", __name__, url_prefix="/admin", cli_group=None)

PER_PAGE = 25
DAYS = 14
ANNOUNCEMENT_MAX = 300
USER_FILTERS = ("all", "admins", "suspended", "social")
MESSAGE_FILTERS = ("new", "handled", "all")
DEFAULTS = {"signups_open": "1", "generation_enabled": "1", "announcement": ""}

# ---------------------------------------------------------------------- site settings

_cache = {"at": 0.0, "values": None}


def settings():
    """Site switches. Cached briefly, because every page reads the announcement."""
    if _cache["values"] is not None and not current_app.testing and time.monotonic() - _cache["at"] < 30:
        return _cache["values"]
    values = dict(DEFAULTS)
    try:
        for row in db.session.execute(db.select(Setting)).scalars():
            values[row.key] = row.value
    except SQLAlchemyError:
        db.session.rollback()  # public pages still work without the database
    _cache.update(at=time.monotonic(), values=values)
    return values


def signups_open():
    return settings()["signups_open"] == "1"


def generation_enabled():
    return settings()["generation_enabled"] == "1"


def _saved_turnstile_keys():
    if not has_app_context():
        return "", ""
    values = settings()
    return values.get("turnstile_site_key", ""), values.get("turnstile_secret_key", "")


turnstile.stored = _saved_turnstile_keys


@bp.app_context_processor
def announcement():
    return {"announcement": settings()["announcement"]}


# ---------------------------------------------------------------------- access


@bp.before_request
@login_required
def admins_only():
    # To anyone else the dashboard does not exist.
    if not current_user.is_admin:
        abort(404)


@bp.after_request
def no_index(response):
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def record(action, target=""):
    db.session.add(AdminAction(admin_email=current_user.email, action=action, target=target[:300]))


def _count(model, *where):
    return db.session.execute(db.select(db.func.count()).select_from(model).where(*where)).scalar_one()


def _per(column, ids):
    """{id: number of rows} for a foreign key column."""
    query = db.select(column, db.func.count()).where(column.in_(ids)).group_by(column)
    return dict(db.session.execute(query).all())


def _grouped(column):
    query = db.select(column, db.func.count()).group_by(column).order_by(db.func.count().desc())
    return db.session.execute(query).all()


def _daily(column):
    """Rows per day for the last DAYS days, oldest first."""
    today = now().date()
    days = [today - timedelta(days=n) for n in range(DAYS - 1, -1, -1)]
    counts = dict.fromkeys(days, 0)
    for (moment,) in db.session.execute(db.select(column).where(column >= days[0])):
        if moment.date() in counts:
            counts[moment.date()] += 1
    return [(day, counts[day]) for day in days]


def _page():
    return max(request.args.get("page", 1, type=int), 1)


def _csv_download(name, rows):
    return Response(
        "\ufeff" + exporters._csv(rows),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ---------------------------------------------------------------------- overview


@bp.route("/")
def overview():
    week, month = now() - timedelta(days=7), now() - timedelta(days=30)
    totals = [
        ("Users", _count(User), f"{_count(User, User.created_at >= week)} new in 7 days"),
        ("Study sets", _count(StudySet), f"{_count(StudySet, StudySet.created_at >= week)} new in 7 days"),
        ("Questions", _count(Question), "across all sets"),
        ("Flashcards", _count(Flashcard), "across all sets"),
        ("Lessons", _count(Lesson), "written from cards"),
        ("Active users", _count(User, User.last_login_at >= month), "signed in within 30 days"),
    ]
    providers = [(oauth.PROVIDERS.get(key, {}).get("label", "Email and password"), n)
                 for key, n in _grouped(User.oauth_provider)]
    levels = [(accounts.STUDY_LEVELS.get(key, "Not given"), n) for key, n in _grouped(User.study_level)]
    difficulties = [(key.title(), n) for key, n in _grouped(StudySet.difficulty)]
    top = db.session.execute(
        db.select(User.id, User.name, db.func.count(StudySet.id))
        .join(StudySet, StudySet.user_id == User.id)
        .group_by(User.id, User.name)
        .order_by(db.func.count(StudySet.id).desc(), User.id)
        .limit(5)
    ).all()
    return render_template(
        "admin/overview.html",
        totals=totals,
        new_messages=_count(ContactMessage, ContactMessage.handled_at.is_(None)),
        charts=[("Sign-ups", _daily(User.created_at)), ("Study sets made", _daily(StudySet.created_at))],
        breakdowns=[("Sign-in method", providers), ("Level of study", levels), ("Set difficulty", difficulties)],
        top=top,
        recent=db.session.execute(db.select(User).order_by(User.id.desc()).limit(5)).scalars().all(),
    )


# ---------------------------------------------------------------------- users


def _user_query():
    search = (request.args.get("q") or "").strip()[:100]
    show = request.args.get("show") or "all"
    query = db.select(User).order_by(User.created_at.desc(), User.id.desc())
    if search:
        query = query.where(db.or_(User.email.icontains(search, autoescape=True),
                                   User.name.icontains(search, autoescape=True),
                                   User.institution.icontains(search, autoescape=True)))
    if show == "admins":
        query = query.where(User.is_admin)
    elif show == "suspended":
        query = query.where(User.is_suspended)
    elif show == "social":
        query = query.where(User.oauth_provider.is_not(None))
    return query, search, show


@bp.route("/users/")
def users():
    query, search, show = _user_query()
    page = db.paginate(query, page=_page(), per_page=PER_PAGE, error_out=False)
    return render_template(
        "admin/users.html", page=page, search=search, show=show, filters=USER_FILTERS,
        set_counts=_per(StudySet.user_id, [u.id for u in page.items]),
    )


@bp.route("/users.csv")
def users_csv():
    rows = [["id", "name", "email", "level", "institution", "field", "country", "sign_in",
             "joined_utc", "last_login_utc", "admin", "suspended"]]
    for u in db.session.execute(db.select(User).order_by(User.id)).scalars():
        rows.append([u.id, u.name, u.email, u.study_level or "", u.institution or "",
                     u.field_of_study or "", u.country or "", u.oauth_provider or "password",
                     u.created_at, u.last_login_at or "", u.is_admin, u.is_suspended])
    record("exported users")
    db.session.commit()
    return _csv_download("questify-users.csv", rows)


def _user_page(user, temporary_password=None, error=None, status=200):
    sets = db.session.execute(
        db.select(StudySet).filter_by(user_id=user.id).order_by(StudySet.created_at.desc())
    ).scalars().all()
    ids = [s.id for s in sets]
    return render_template(
        "admin/user.html", user=user, sets=sets, temporary_password=temporary_password, error=error,
        question_counts=_per(Question.set_id, ids), card_counts=_per(Flashcard.set_id, ids),
        has_password=user.password_hash.startswith(("scrypt:", "pbkdf2:")),
    ), status


@bp.route("/users/<int:user_id>/", methods=["GET", "POST"])
def user(user_id):
    person = db.get_or_404(User, user_id)
    if request.method == "GET":
        return _user_page(person)

    action = request.form.get("action")
    if action not in ("suspend", "restore", "promote", "demote", "password", "delete"):
        abort(400)
    if person.id == current_user.id:
        return _user_page(person, error="You cannot do that to your own account. Ask another admin.", status=400)
    if person.is_admin and action in ("suspend", "delete", "password"):
        return _user_page(person, error="Remove their admin access first.", status=400)
    back = redirect(url_for("admin.user", user_id=person.id), code=303)

    if action == "password":
        if not person.password_hash.startswith(("scrypt:", "pbkdf2:")):
            return _user_page(person, error="This account signs in with Google or Apple.", status=400)
        temporary = secrets.token_urlsafe(12)
        person.password_hash = accounts.hash_password(temporary)
        record("set a temporary password", person.email)
        db.session.commit()
        return _user_page(person, temporary_password=temporary)  # shown once, never stored
    if action == "delete":
        if (request.form.get("confirm_email") or "").strip().lower() != person.email:
            return _user_page(person, error="Type the account's email address exactly to delete it.", status=400)
        record("deleted account", person.email)
        delete_account(person)
        return redirect(url_for("admin.users"), code=303)

    if action in ("suspend", "restore"):
        person.is_suspended = action == "suspend"
    else:
        person.is_admin = action == "promote"
    record({"suspend": "suspended account", "restore": "restored account",
            "promote": "gave admin access", "demote": "removed admin access"}[action], person.email)
    db.session.commit()
    return back


# ---------------------------------------------------------------------- study sets


@bp.route("/sets/")
def sets():
    search = (request.args.get("q") or "").strip()[:100]
    query = db.select(StudySet).order_by(StudySet.created_at.desc(), StudySet.id.desc())
    if search:
        query = query.where(db.or_(StudySet.title.icontains(search, autoescape=True),
                                   StudySet.filename.icontains(search, autoescape=True)))
    page = db.paginate(query, page=_page(), per_page=PER_PAGE, error_out=False)
    ids = [s.id for s in page.items]
    owners = {u.id: u for u in db.session.execute(
        db.select(User).where(User.id.in_([s.user_id for s in page.items if s.user_id]))
    ).scalars()}
    return render_template(
        "admin/sets.html", page=page, search=search, owners=owners,
        question_counts=_per(Question.set_id, ids), card_counts=_per(Flashcard.set_id, ids),
    )


@bp.route("/sets/<int:set_id>/delete/", methods=["POST"])
def delete_set(set_id):
    study_set = db.get_or_404(StudySet, set_id)
    record("deleted study set", f"#{study_set.id} {study_set.title}")
    db.session.delete(study_set)
    db.session.commit()
    return redirect(url_for("admin.sets"), code=303)


# ---------------------------------------------------------------------- contact messages


@bp.route("/messages/")
def messages():
    show = request.args.get("show") or "new"
    query = db.select(ContactMessage).order_by(ContactMessage.id.desc())
    if show == "new":
        query = query.where(ContactMessage.handled_at.is_(None))
    elif show == "handled":
        query = query.where(ContactMessage.handled_at.is_not(None))
    page = db.paginate(query, page=_page(), per_page=PER_PAGE, error_out=False)
    return render_template("admin/messages.html", page=page, show=show, filters=MESSAGE_FILTERS)


@bp.route("/messages/<int:message_id>/", methods=["POST"])
def message(message_id):
    item = db.get_or_404(ContactMessage, message_id)
    action = request.form.get("action")
    if action == "delete":
        record("deleted message", f"#{item.id} from {item.email}")
        db.session.delete(item)
    elif action in ("handle", "reopen"):
        item.handled_at = now() if action == "handle" else None
        record("handled message" if action == "handle" else "reopened message", f"#{item.id}")
    else:
        abort(400)
    db.session.commit()
    show = request.form.get("show")
    return redirect(url_for("admin.messages", show=show if show in MESSAGE_FILTERS else "new"), code=303)


@bp.route("/messages.csv")
def messages_csv():
    rows = [["id", "received_utc", "name", "email", "topic", "message", "handled_utc"]]
    for m in db.session.execute(db.select(ContactMessage).order_by(ContactMessage.id)).scalars():
        rows.append([m.id, m.created_at, m.name, m.email, m.topic, m.message, m.handled_at or ""])
    record("exported messages")
    db.session.commit()
    return _csv_download("questify-messages.csv", rows)


# ---------------------------------------------------------------------- activity, system


@bp.route("/activity/")
def activity():
    query = db.select(AdminAction).order_by(AdminAction.id.desc())
    page = db.paginate(query, page=_page(), per_page=50, error_out=False)
    return render_template("admin/activity.html", page=page)


def _status():
    """What is switched on. Names and yes/no only, never a key or a connection string."""
    env = lambda name: bool((os.getenv(name) or "").strip())  # noqa: E731
    providers = oauth.configured()
    return [
        ("Database", {"postgresql": "PostgreSQL", "sqlite": "SQLite", "mysql": "MySQL"}.get(
            db.engine.dialect.name, db.engine.dialect.name), True),
        ("Gemini API key", "Set" if env("GEMINI_API_KEY") else "Missing", env("GEMINI_API_KEY")),
        ("Gemini model", os.getenv("GEMINI_MODEL") or gemini.DEFAULT_MODEL, True),
        ("Cloudflare bot check", "On" if turnstile.site_key() else "Off", bool(turnstile.site_key())),
        ("Google sign-in", "On" if "google" in providers else "Off", "google" in providers),
        ("Apple sign-in", "On" if "apple" in providers else "Off", "apple" in providers),
        ("Contact email copies", "On" if env("SMTP_HOST") else "Off", env("SMTP_HOST")),
        ("Running on a host", "Yes" if accounts.is_hosted() else "No, this computer", True),
    ]


@bp.route("/system/", methods=["GET", "POST"])
def system():
    if request.method == "POST":
        current = settings()
        wanted = {
            "signups_open": "1" if request.form.get("signups_open") else "0",
            "generation_enabled": "1" if request.form.get("generation_enabled") else "0",
            "announcement": accounts.clean_line(request.form.get("announcement"))[:ANNOUNCEMENT_MAX],
        }
        for key, value in wanted.items():
            if value != current[key]:
                db.session.merge(Setting(key=key, value=value))
                record("changed setting", f"{key} = {value or '(empty)'}")
        db.session.commit()
        _cache["values"] = None
        return redirect(url_for("admin.system", saved=1), code=303)
    return _system_page()


def _system_page(error=None, status=200, site_key=None):
    saved_site, saved_secret = _saved_turnstile_keys()
    return render_template(
        "admin/system.html", status=_status(), values=settings(),
        saved=request.args.get("saved"), announcement_max=ANNOUNCEMENT_MAX,
        turnstile_error=error, keys_saved=bool(saved_site and saved_secret),
        keys_from_environment=turnstile.from_environment(),
        entered_site_key=saved_site if site_key is None else site_key,  # the secret is never sent back
    ), status


def _forget_turnstile_keys():
    db.session.execute(db.delete(Setting).where(Setting.key.in_(("turnstile_site_key", "turnstile_secret_key"))))
    _cache["values"] = None


@bp.route("/system/turnstile/", methods=["POST"])
def turnstile_keys():
    action = request.form.get("action")
    if action == "remove":
        _forget_turnstile_keys()
        record("removed Turnstile keys")
        db.session.commit()
        return redirect(url_for("admin.system", saved=1), code=303)
    if action != "save":
        abort(400)

    site = (request.form.get("site_key") or "").strip()
    secret = (request.form.get("secret_key") or "").strip()
    if not all(0 < len(k) <= 200 and k.isprintable() and " " not in k for k in (site, secret)):
        return _system_page("Enter both the site key and the secret key.", 400, site)
    if accounts.is_hosted() and turnstile.is_test_secret(secret):
        return _system_page("Those are Cloudflare's test keys. They do not stop bots.", 400, site)
    # Saving keys that do not work would lock everyone, admins included, out of logging in.
    if not turnstile.verify(secret, request.form.get("cf-turnstile-response"), request.remote_addr):
        return _system_page(
            "Cloudflare did not accept those keys. Check that both belong to the same widget "
            "and that this site's address is in the widget's hostnames.", 400, site)
    db.session.merge(Setting(key="turnstile_site_key", value=site))
    db.session.merge(Setting(key="turnstile_secret_key", value=secret))
    record("saved Turnstile keys")  # never the values
    db.session.commit()
    _cache["values"] = None
    return redirect(url_for("admin.system", saved=1), code=303)


# ---------------------------------------------------------------------- command line


@bp.cli.command("turnstile-off")
def turnstile_off():
    """Remove the saved Turnstile keys, if the check ever stops people logging in."""
    _forget_turnstile_keys()
    db.session.add(AdminAction(admin_email="command line", action="removed Turnstile keys", target=""))
    db.session.commit()
    click.echo("Saved Turnstile keys removed.")


@bp.cli.command("make-admin")
@click.argument("email")
@click.option("--remove", is_flag=True, help="Take admin access away instead.")
def make_admin(email, remove):
    """Give an existing account access to the admin dashboard."""
    person = db.session.execute(
        db.select(User).filter_by(email=email.strip().lower())
    ).scalar_one_or_none()
    if person is None:
        raise click.ClickException("No account has that email address. Sign up on the site first.")
    person.is_admin = not remove
    db.session.add(AdminAction(
        admin_email="command line",
        action="removed admin access" if remove else "gave admin access",
        target=person.email,
    ))
    db.session.commit()
    click.echo("Admin access removed." if remove else "Admin access given.")
