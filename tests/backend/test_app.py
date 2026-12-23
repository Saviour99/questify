"""Backend tests. The Gemini HTTP call is always mocked; no key or network needed."""
import csv
import io
import itertools
import base64
import json
import time
import os
import re
import sqlite3
import subprocess
import sys
import tempfile

from urllib.parse import unquote

import pytest
from urllib.parse import parse_qs, urlsplit

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

# Set before importing the app, so a developer's .env (and real database) is never used.
_db_dir = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_db_dir, "test.db")
os.environ["GEMINI_API_KEY"] = "test-key"
os.environ["GEMINI_MODEL"] = "gemini-3.6-flash"
os.environ["SECRET_KEY"] = "test-secret"
# Empty rather than removed, so load_dotenv cannot fill them from a developer's .env.
for _name in ("SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "CONTACT_TO",
              "RAILWAY_ENVIRONMENT", "RENDER", "VERCEL", "FLY_APP_NAME", "DYNO", "K_SERVICE",
              "TRUSTED_PROXY_HOPS", "TURNSTILE_SITE_KEY", "TURNSTILE_SECRET_KEY"):
    os.environ[_name] = ""

import requests  # noqa: E402
from docx import Document  # noqa: E402
from flask_migrate import upgrade  # noqa: E402
from jinja2 import DictLoader  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.util import Inches  # noqa: E402
from pypdf import PdfWriter  # noqa: E402

import accounts  # noqa: E402
import app as app_module  # noqa: E402
import exporters  # noqa: E402
import extraction  # noqa: E402
import gemini
import oauth
import turnstile  # noqa: E402
import generator  # noqa: E402
import mailer  # noqa: E402
from models import ContactMessage, Lesson, Question, StudySet, User, db  # noqa: E402

app = app_module.app
TEXT = "Opportunity cost and marginal analysis govern rational allocation decisions. " * 12

# Minimal stand-ins so backend tests do not depend on the real templates.
TEMPLATES = {
    "index.html": "home",
    "about.html": "about",
    "contact.html": "contact",
    "creator.html": "creator",
    "account.html": "{{ error or '' }} {{ current_user.institution or '' }}",
    "upload.html": "upload {{ max_upload_mb }} {{ error or '' }} {{ form.get('difficulty', '') }}",
    "quiz.html": "{{ study_set.title }} {{ study_set.notice or '' }}"
    "{% for q in questions %}[{{ q['number'] }}|{{ q['stem'] }}|{{ q['options'][q['answer_index']] }}]{% endfor %}",
    "flashcards.html": "{{ error or '' }}{% for c in cards %}[{{ c['front'] }}]{% endfor %}",
    "lesson.html": "{{ lesson['title'] }}{% for s in lesson['sections'] %}{{ s['heading'] }}{% endfor %}",
    "error.html": "error {{ code }} {{ message }}",
    "features.html": "features",
    "how_it_works.html": "how",
    "use_cases.html": "use",
    "faq.html": "faq",
    "help.html": "help",
    "privacy.html": "privacy",
    "terms.html": "terms",
    "signup.html": "signup {{ error or '' }} {{ form.get('email', '') }}",
    "login.html": "login {{ error or '' }} next={{ next or '' }} "
    "<input name=csrf_token value={{ csrf_token() }}>",
    "library.html": "{% for s in sets %}[{{ s['title'] }}|{{ s['token'] }}|{{ s['question_count'] }}|"
    "{{ s['card_count'] }}|{{ s['has_quiz'] }}{{ s['has_cards'] }}{{ s['has_lesson'] }}]{% endfor %}",
}


@pytest.fixture(scope="session", autouse=True)
def schema():
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False  # covered by its own tests
    app.jinja_env.loader = DictLoader(TEMPLATES)
    with app.app_context():
        upgrade()


@pytest.fixture(autouse=True)
def reset():
    for limiter in (app_module.limiter, app_module.login_limiter,
                    app_module.signup_limiter, app_module.contact_limiter):
        limiter.reset()


_emails = (f"user{n}@example.com" for n in itertools.count())


def signed_in_client(password="correct horse"):
    email = next(_emails)
    with app.app_context():
        user = User(name="Test User", email=email, password_hash=accounts.hash_password(password))
        db.session.add(user)
        db.session.commit()
        user_id = user.id
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True
    client.email, client.user_id = email, user_id
    return client


@pytest.fixture
def client():
    return signed_in_client()


@pytest.fixture
def anon():
    return app.test_client()


class FakeResponse:
    def __init__(self, status=200, data=None, raw=None):
        self.status_code = status
        self._body = {
            "steps": [
                {"type": "thought", "content": [{"type": "text", "text": "thinking"}]},
                {"type": "model_output", "content": [{"type": "text", "text": raw or json.dumps(data)}]},
            ]
        }

    def json(self):
        return self._body


def mock_api(monkeypatch, *replies):
    """Serve replies in order (the last one repeats). Returns the captured calls."""
    calls, queue = [], list(replies)

    def post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "body": json, "timeout": timeout})
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(gemini.requests, "post", post)
    return calls


TOPICS = ["tariffs", "auctions", "inflation", "monopsony", "insurance", "queues", "patents",
          "pensions", "exchange", "credit", "carbon", "housing"]


def question(n, **changes):
    topic = TOPICS[n % len(TOPICS)] + str(n)
    item = {
        "source_basis": "marginal analysis",
        "topic": topic,
        "cognitive_level": "analyse",
        "stem": f"A regulator studying {topic} observes a {topic} response opposite to the "
        f"{topic} forecast ({topic}a, {topic}b, {topic}c, {topic}d). Which mechanism explains this?",
        "correct_option": {"text": f"Right mechanism for {topic}", "rationale": "Follows from margins."},
        "distractors": [
            {"misconception": "m", "text": f"Wrong mechanism {i} for {topic}", "rationale": "Ignores margins."}
            for i in range(3)
        ],
        "explanation": "The marginal unit decides the outcome.",
    }
    item.update(changes)
    return item


def questions(count):
    return quiz_reply([question(i) for i in range(count)])


def quiz_reply(items):
    return FakeResponse(data={"title": "Marginal Analysis", "questions": items})


def cards_reply(count=12):
    return FakeResponse(data={"title": "Cards", "cards": [
        {"front": f"Why does the {word} mechanism change {word} behaviour in {word} markets?",
         "back": f"Because the {word} margin shifts incentives for every actor involved.",
         "hint": "Think at the margin.", "topic": "margins"}
        for word in TOPICS[:count]
    ]})


LESSON = {
    "title": "Thinking at the margin", "overview": "Why margins matter.",
    "sections": [
        {"heading": f"Part {i}", "body": "Reasoning about margins. " * 10, "key_points": ["One"]}
        for i in range(2)
    ],
    "check_yourself": [{"question": f"Why {i}?", "answer": "Because."} for i in range(2)],
}


def post_text(client, **data):
    return client.post("/upload/", data={"text": TEXT, "mode": "quiz", "num_questions": "5", **data})


# ------------------------------------------------------------------ pages


def test_pages_and_redirects(client):
    for path in ("/", "/home/", "/about/", "/contact/", "/creator/", "/upload/"):
        assert client.get(path).status_code == 200, path
    assert b"upload 20" in client.get("/upload/").data
    assert client.get("/admin/").status_code == 404  # not an admin
    assert client.get("/mcqs/").headers["Location"] == "/upload/"
    assert client.get("/healthz").data == b"ok"


def test_turnstile_test_keys_are_refused_on_a_live_server(monkeypatch):
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "1x00000000000000000000AA")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "1x0000000000000000000000000000000AA")
    import turnstile
    assert turnstile.site_key() == "1x00000000000000000000AA"
    monkeypatch.setenv("VERCEL", "1")
    assert turnstile.site_key() == ""


def test_favicon_is_served_at_the_root(client):
    response = client.get("/favicon.ico")
    assert response.status_code == 200
    assert response.data[:4] == b"\x00\x00\x01\x00"


def test_unknown_pages_use_error_template(client):
    assert client.get("/nope").data.startswith(b"error 404")
    response = client.get("/set/does-not-exist/quiz/")
    assert response.status_code == 404
    assert response.headers["X-Robots-Tag"].startswith("noindex")


def test_pages_work_without_api_key_and_generation_says_why(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert client.get("/upload/").status_code == 200
    response = post_text(client)
    assert response.status_code == 503
    assert b"GEMINI_API_KEY" in response.data


def test_database_url_rewrite(monkeypatch):
    for prefix in ("postgres://", "postgresql://"):
        monkeypatch.setenv("DATABASE_URL", prefix + "u@h/db")
        assert app_module.database_uri() == "postgresql+psycopg://u@h/db"


# ------------------------------------------------------------------ validation


def test_options_are_shuffled_and_answer_tracked():
    positions = set()
    for _ in range(200):
        result, length_cue = generator.validate_question(question(1), "medium")
        assert result["options"][result["answer_index"]].startswith("Right mechanism")
        assert result["option_rationales"][result["answer_index"]] == "Follows from margins."
        assert len(set(result["options"])) == 4 and not length_cue
        positions.add(result["answer_index"])
    assert positions == {0, 1, 2, 3}


@pytest.mark.parametrize("changes", [
    {"distractors": question(1)["distractors"][:2]},
    {"distractors": [{"text": "All of the above", "rationale": "r"}] + question(1)["distractors"][1:]},
    {"distractors": [{"text": "Both A and B", "rationale": "r"}] + question(1)["distractors"][1:]},
    {"distractors": [question(1)["correct_option"]] + question(1)["distractors"][1:]},
    {"correct_option": {"text": "", "rationale": "r"}},
    {"correct_option": None},
    {"stem": "According to the passage, what is the mechanism that operates in this case?"},
    {"stem": "Marginal analysis says the ______ unit decides how resources are allocated."},
    {"explanation": "Option B is right because of margins."},
])
def test_bad_questions_are_dropped(changes):
    assert generator.validate_question(question(1, **changes), "medium") is None


def test_source_references_are_rejected_but_subject_wording_is_not():
    bad = "In the lecture, which mechanism was said to dominate the market outcome here?"
    assert generator.validate_question(question(1, stem=bad), "medium") is None
    fine = "A beam cracks where stress in the material concentrates. Which mechanism explains it?"
    assert generator.validate_question(question(1, stem=fine), "medium") is not None


def test_length_cue_is_flagged():
    long = {"text": "Right, because " + "of many carefully qualified conditions " * 4, "rationale": "r"}
    assert generator.validate_question(question(1, correct_option=long), "hard")[1] is True


def test_prompt_levels_differ():
    masters, phd = generator.quiz_prompt(5, "medium"), generator.quiz_prompt(5, "hard")
    assert "boundary condition" in phd and "boundary condition" not in masters
    levels = generator.quiz_schema("hard")["properties"]["questions"]["items"]["properties"]
    assert "apply" not in levels["cognitive_level"]["enum"]


# ------------------------------------------------------------------ upload flow


def test_quiz_is_generated_saved_and_shown(client, monkeypatch):
    calls = mock_api(monkeypatch, questions(7))
    response = post_text(client)
    assert response.status_code == 303
    assert response.headers["Location"].endswith("/quiz/")
    page = client.get(response.headers["Location"])
    assert page.data.count(b"Right mechanism") == 5
    assert b"Marginal Analysis" in page.data
    assert len(calls) == 1
    body = calls[0]["body"]
    assert body["store"] is False and body["model"] == "gemini-3.6-flash"
    assert body["response_format"]["mime_type"] == "application/json"
    assert calls[0]["headers"]["Api-Revision"] == "2026-05-20"
    assert "Opportunity cost" in body["input"]


def test_retries_once_when_too_few_and_notes_shortfall(client, monkeypatch):
    calls = mock_api(monkeypatch, questions(2), quiz_reply([question(1), question(2)]))
    response = post_text(client)
    assert len(calls) == 2
    assert "already exist" in calls[1]["body"]["input"]
    assert b"Only 3 of 5" in client.get(response.headers["Location"]).data


def test_bad_json_is_retried_then_reported(client, monkeypatch):
    calls = mock_api(monkeypatch, FakeResponse(raw="not json {"))
    response = post_text(client)
    assert response.status_code == 502 and b"unreadable" in response.data
    assert len(calls) == 2


def test_both_mode_and_lesson(client, monkeypatch):
    mock_api(monkeypatch, questions(5), cards_reply())
    response = post_text(client, mode="both", num_cards="10")
    token = response.headers["Location"].split("/")[2]
    assert client.get(f"/set/{token}/flashcards/").data.count(b"[") == 10
    assert client.get(f"/set/{token}/lesson/").status_code == 404

    calls = mock_api(monkeypatch, FakeResponse(data=LESSON))
    response = client.post(f"/set/{token}/lesson/")
    assert response.status_code == 303
    assert b"Thinking at the margin" in client.get(response.headers["Location"]).data
    assert client.post(f"/set/{token}/lesson/").status_code == 303
    assert len(calls) == 1  # an existing lesson is not regenerated


def test_flashcards_mode_redirects_and_lesson_failure_rerenders(client, monkeypatch):
    mock_api(monkeypatch, cards_reply())
    response = post_text(client, mode="flashcards", num_cards="10")
    assert response.headers["Location"].endswith("/flashcards/")
    mock_api(monkeypatch, FakeResponse(429))
    response = client.post(response.headers["Location"].replace("flashcards", "lesson"))
    assert response.status_code == 429
    assert b"quota" in response.data and b"mechanism" in response.data


def test_cards_failure_keeps_the_quiz(client, monkeypatch):
    # The two requests run in parallel, so answer by schema rather than by call order.
    def post(url, headers=None, json=None, timeout=None):
        wants_cards = "cards" in json["response_format"]["schema"]["properties"]
        return FakeResponse(500) if wants_cards else questions(5)

    monkeypatch.setattr(gemini.requests, "post", post)
    response = post_text(client, mode="both")
    assert response.status_code == 303
    assert b"Flashcards could not be generated" in client.get(response.headers["Location"]).data


@pytest.mark.parametrize("status", [429, 503, 404])
def test_model_fallback(client, monkeypatch, status):
    calls = mock_api(monkeypatch, FakeResponse(status), questions(5))
    assert post_text(client).status_code == 303
    assert [c["body"]["model"] for c in calls] == ["gemini-3.6-flash", "gemini-3.8-flash"]


def test_quota_timeout_and_network_errors(client, monkeypatch):
    calls = mock_api(monkeypatch, FakeResponse(429))
    response = post_text(client, difficulty="hard")
    assert response.status_code == 429 and b"quota" in response.data and b"hard" in response.data
    assert len(calls) == 3
    mock_api(monkeypatch, requests.Timeout())
    assert b"too long" in post_text(client).data
    mock_api(monkeypatch, requests.ConnectionError())
    assert post_text(client).status_code == 502
    with app.app_context():
        assert not db.session.execute(db.select(StudySet).filter_by(difficulty="hard")).all()


def test_rate_limit(client, monkeypatch):
    mock_api(monkeypatch, questions(5))
    codes = [post_text(client).status_code for _ in range(6)]
    assert codes == [303] * 5 + [429]


@pytest.mark.parametrize("data", [
    {"num_questions": "7"}, {"difficulty": "phd"}, {"mode": "x"}, {"text": ""}, {"text": "too short"},
])
def test_invalid_input(client, data):
    assert post_text(client, **data).status_code == 400


# ------------------------------------------------------------------ files


def upload_file(client, name, content):
    return client.post("/upload/", data={"mode": "quiz", "num_questions": "5",
                                         "file": (io.BytesIO(content), name)})


@pytest.mark.parametrize("name,content", [
    ("a.exe", b"x" * 500), ("a.txt", b""), ("a.pdf", b"not a pdf"), ("a.docx", b"not a zip"),
    ("a.pptx", b"PK\x03\x04junk"), ("a.txt", b"\x00\x01" * 500),
])
def test_unreadable_files(client, name, content):
    assert upload_file(client, name, content).status_code == 400


def test_oversized_file_and_request(client):
    response = upload_file(client, "a.txt", b"a" * (extraction.MAX_UPLOAD_BYTES + 1))
    assert response.status_code == 400 and b"20 MB" in response.data
    response = upload_file(client, "a.txt", b"a" * (extraction.MAX_UPLOAD_BYTES + 2 * 1024 * 1024))
    assert response.status_code == 413 and response.data.startswith(b"error 413")


def test_large_pasted_text_is_accepted_and_capped(client, monkeypatch):
    calls = mock_api(monkeypatch, questions(5))
    text = "START " + "filler words here " * 50_000 + " THEEND"
    response = client.post("/upload/", data={"text": text, "mode": "quiz", "num_questions": "5"})
    assert response.status_code == 303
    sent = calls[0]["body"]["input"]
    assert "START" in sent and "THEEND" in sent and len(sent) < 220_000
    assert b"excerpts" in client.get(response.headers["Location"]).data


def make_docx():
    document, out = Document(), io.BytesIO()
    document.add_paragraph("DOCX-PARAGRAPH " + TEXT)
    document.add_table(rows=1, cols=1).rows[0].cells[0].text = "DOCX-TABLE"
    document.save(out)
    return out.getvalue()


def make_pptx():
    presentation, out = Presentation(), io.BytesIO()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(2))
    box.text_frame.text = "PPTX-BODY " + TEXT
    slide.notes_slide.notes_text_frame.text = "PPTX-NOTES"
    presentation.save(out)
    return out.getvalue()


@pytest.mark.parametrize("name,content,expected", [
    ("notes.txt", TEXT.encode(), ["Opportunity cost"]),
    ("notes.MD", b"\xef\xbb\xbf" + TEXT.encode(), ["Opportunity cost"]),
    ("notes.docx", make_docx(), ["DOCX-PARAGRAPH", "DOCX-TABLE"]),
    ("deck.pptx", make_pptx(), ["PPTX-BODY", "PPTX-NOTES"]),
])
def test_text_formats(client, monkeypatch, name, content, expected):
    calls = mock_api(monkeypatch, questions(5))
    assert upload_file(client, name, content).status_code == 303
    for marker in expected:
        assert marker in calls[0]["body"]["input"]


def blank_pdf(pages=1, password=None):
    writer, out = PdfWriter(), io.BytesIO()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if password:
        writer.encrypt(password, algorithm="RC4-128")
    writer.write(out)
    return out.getvalue()


def test_small_pdf_goes_inline(client, monkeypatch):
    calls = mock_api(monkeypatch, questions(5))
    assert upload_file(client, "scan.pdf", blank_pdf()).status_code == 303
    document, text = calls[0]["body"]["input"]
    assert document["type"] == "document" and document["mime_type"] == "application/pdf"
    assert "attached PDF" in text["text"]


def test_unusable_pdfs(client):
    assert b"scanned" in upload_file(client, "big.pdf", blank_pdf(extraction.INLINE_PDF_MAX_PAGES + 1)).data
    assert b"password" in upload_file(client, "locked.pdf", blank_pdf(password="x")).data


def test_long_extracted_text_is_capped():
    text, notice = extraction.cap_text("a" * (extraction.MAX_TEXT_CHARS * 3))
    assert len(text) < extraction.MAX_TEXT_CHARS * 1.01 and notice


def test_logs_never_contain_content_or_key(client, monkeypatch, caplog):
    monkeypatch.setenv("GEMINI_API_KEY", "SECRET-KEY-VALUE")
    mock_api(monkeypatch, FakeResponse(raw="Opportunity SECRET-BODY"))
    post_text(client)
    mock_api(monkeypatch, RuntimeError("SECRET-CONTENT"))
    assert post_text(client).status_code == 500
    for secret in ("SECRET-KEY-VALUE", "SECRET-BODY", "SECRET-CONTENT", "Opportunity"):
        assert secret not in caplog.text


# ------------------------------------------------------------------ accounts


def signup(client, **data):
    fields = {"name": "Ama", "email": next(_emails), "password": "long enough",
              "study_level": "phd", "accept_terms": "1", **data}
    fields.setdefault("password_confirm", fields["password"])
    return client.post("/signup/", data=fields)


def test_static_pages_are_public(anon):
    for path in ("/features/", "/how-it-works/", "/use-cases/", "/faq/", "/help/",
                 "/privacy/", "/terms/", "/signup/", "/login/", "/contact/"):
        assert anon.get(path).status_code == 200, path


@pytest.mark.parametrize("method,path,target", [
    ("get", "/upload/", "/upload/"),
    ("post", "/upload/", "/upload/"),
    ("get", "/library/", "/library/"),
    ("get", "/set/abc/export/quiz-csv/", "/set/abc/export/quiz-csv/"),
    ("post", "/set/abc/lesson/", "/set/abc/flashcards/"),
    ("post", "/set/abc/delete/", "/library/"),
])
def test_login_is_required(anon, monkeypatch, method, path, target):
    calls = mock_api(monkeypatch, questions(5))
    response = getattr(anon, method)(path)
    assert response.status_code in (302, 303)
    location = response.headers["Location"]
    assert location.startswith("/login/?next=")
    assert unquote(location.split("next=")[1]) == target
    assert not calls


def test_signup_login_logout(anon):
    response = signup(anon, email="  New.Person@Example.COM ")
    assert response.status_code == 303 and response.headers["Location"] == "/upload/"
    assert anon.get("/upload/").status_code == 200
    with app.app_context():
        user = db.session.execute(db.select(User).filter_by(email="new.person@example.com")).scalar_one()
        assert "long enough" not in user.password_hash
    assert anon.post("/logout/").headers["Location"] == "/home/"
    assert anon.get("/upload/").status_code == 302
    assert anon.get("/logout/").status_code == 405

    good = {"email": "new.person@example.com", "password": "long enough"}
    response = anon.post("/login/?next=/library/", data=good)
    assert response.status_code == 303 and response.headers["Location"] == "/library/"
    assert "remember_token" not in response.headers.get("Set-Cookie", "")
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie


def test_remember_me_is_dropped_on_logout(anon):
    email = next(_emails)
    signup(anon, email=email)
    anon.post("/logout/")
    anon.post("/login/", data={"email": email, "password": "long enough", "remember": "on"})
    assert anon.get_cookie("remember_token") is not None
    anon.post("/logout/")
    assert anon.get_cookie("remember_token") is None
    assert anon.get("/library/").status_code == 302


def test_wrong_credentials_are_generic(anon):
    email = next(_emails)
    signup(anon, email=email)
    anon.post("/logout/")
    wrong = anon.post("/login/", data={"email": email, "password": "not the password"})
    unknown = anon.post("/login/", data={"email": "nobody@example.com", "password": "whatever1"})
    for response in (wrong, unknown):
        assert response.status_code == 401 and b"Wrong email or password." in response.data


@pytest.mark.parametrize("data", [
    {"name": ""}, {"email": "nope"}, {"email": "a@b"}, {"password": "short"}, {"password": "x" * 129},
])
def test_bad_signup(anon, data):
    assert signup(anon, **data).status_code == 400


def test_duplicate_email(anon):
    email = next(_emails)
    assert signup(anon, email=email).status_code == 303
    response = signup(app.test_client(), email=email.upper())
    assert response.status_code == 400 and b"already exists" in response.data


@pytest.mark.parametrize("target", [
    "https://evil.test/", "//evil.test", "/\\evil.test", "/\t/evil.test", "javascript:alert(1)", "library",
])
def test_unsafe_next_is_ignored(anon, target):
    email = next(_emails)
    signup(anon, email=email)
    anon.post("/logout/")
    response = anon.post("/login/", query_string={"next": target},
                         data={"email": email, "password": "long enough"})
    assert response.headers["Location"] == "/library/"


def test_login_and_signup_are_rate_limited(anon):
    data = {"email": "nobody@example.com", "password": "whatever1"}
    codes = [anon.post("/login/", data=data).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]
    codes = [signup(app.test_client()).status_code for _ in range(6)]
    assert codes == [303] * 5 + [429]


def test_secret_key_rules(monkeypatch, tmp_path):
    monkeypatch.setenv("SECRET_KEY", "")
    first = accounts.secret_key(str(tmp_path))
    assert len(first) == 64 and accounts.secret_key(str(tmp_path)) == first
    assert (tmp_path / "secret_key").stat().st_mode & 0o077 == 0
    monkeypatch.setenv("RENDER", "true")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        accounts.secret_key(str(tmp_path))


# ------------------------------------------------------------------ ownership


def make_set(client, monkeypatch):
    mock_api(monkeypatch, questions(5), cards_reply())
    response = post_text(client, mode="both", num_cards="10")
    assert response.status_code == 303
    return response.headers["Location"].split("/")[2]


def test_sets_are_private_to_their_owner(client, anon, monkeypatch):
    token = make_set(client, monkeypatch)
    other = signed_in_client()
    calls = mock_api(monkeypatch, FakeResponse(data=LESSON))
    for who in (other, anon):
        assert who.get(f"/set/{token}/quiz/").status_code == 404
        assert who.get(f"/set/{token}/flashcards/").status_code == 404
        assert who.get(f"/set/{token}/lesson/").status_code == 404
    assert other.post(f"/set/{token}/lesson/").status_code == 404
    assert other.post(f"/set/{token}/delete/").status_code == 404
    assert other.get(f"/set/{token}/export/quiz-csv/").status_code == 404
    assert token.encode() not in other.get("/library/").data
    assert not calls
    assert client.get(f"/set/{token}/quiz/").status_code == 200


def test_library_and_delete(client, monkeypatch):
    token = make_set(client, monkeypatch)
    assert f"[Marginal Analysis|{token}|5|10|TrueTrueFalse]".encode() in client.get("/library/").data
    mock_api(monkeypatch, FakeResponse(data=LESSON))
    client.post(f"/set/{token}/lesson/")
    assert b"TrueTrueTrue" in client.get("/library/").data
    with app.app_context():
        set_id = db.session.execute(db.select(StudySet.id).filter_by(token=token)).scalar_one()
    response = client.post(f"/set/{token}/delete/")
    assert response.status_code == 303 and response.headers["Location"] == "/library/"
    assert client.get(f"/set/{token}/quiz/").status_code == 404
    with app.app_context():
        assert not db.session.execute(db.select(Question).filter_by(set_id=set_id)).all()


def test_ownerless_sets_stay_viewable_but_cannot_be_deleted(client, anon):
    with app.app_context():
        study_set = StudySet(title="Old", difficulty="medium")
        study_set.questions = [Question(number=1, data={"stem": "s", "options": list("abcd"), "answer_index": 0})]
        db.session.add(study_set)
        db.session.commit()
        token = study_set.token
    assert anon.get(f"/set/{token}/quiz/").status_code == 200
    assert client.post(f"/set/{token}/delete/").status_code == 404


# ------------------------------------------------------------------ export


def test_exports(client, monkeypatch):
    nasty = question(0, stem='=HYPERLINK("http://x") {braces} ~tilde #hash: line one\n\n// line two of it')
    mock_api(monkeypatch, quiz_reply([nasty] + [question(i) for i in range(1, 5)]), cards_reply())
    token = post_text(client, mode="both", num_cards="10").headers["Location"].split("/")[2]

    response = client.get(f"/set/{token}/export/quiz-csv/")
    assert response.headers["Content-Disposition"] == 'attachment; filename="marginal-analysis-quiz.csv"'
    assert response.mimetype == "text/csv"
    rows = list(csv.reader(io.StringIO(response.data.decode("utf-8-sig"))))
    assert len(rows) == 6 and rows[1][1].startswith("'=HYPERLINK")
    assert rows[1][2 + "ABCD".index(rows[1][6])] == "Right mechanism for tariffs0"

    rows = list(csv.reader(io.StringIO(client.get(f"/set/{token}/export/cards-csv/").data.decode())))
    assert len(rows) == 10 and len(rows[0]) == 2 and rows[0][0].startswith("Why")

    gift = client.get(f"/set/{token}/export/quiz-gift/").data.decode()
    blocks = gift.strip().split("\n\n")
    assert len(blocks) == 5
    assert r"\{braces\} \~tilde \#hash\: line one\n\n// line two" in blocks[0]
    for block in blocks:
        assert len(re.findall(r"^\t=", block, re.M)) == 1 and len(re.findall(r"^\t~", block, re.M)) == 3
    assert client.get(f"/set/{token}/export/pdf/").status_code == 404


@pytest.mark.parametrize("value", ["=1+1", "+1", "-1", "@SUM(A1)", "  =1", "\t=1"])
def test_formula_cells_are_neutralised(value):
    assert exporters.cards_csv(None, [{"front": value, "back": "b"}]).lstrip('"').startswith("'")


# ------------------------------------------------------------------ contact


CONTACT = {"name": "Kofi", "email": "kofi@example.com", "topic": "support",
           "message": "Hello, I need help with an upload.", "website": ""}


def stored():
    with app.app_context():
        return db.session.execute(db.select(db.func.count(ContactMessage.id))).scalar_one()


def test_contact_message_is_stored_and_listed(anon):
    before = stored()
    response = anon.post("/contact/", data={**CONTACT, "message": "Hello \x1b[31m there, friend."})
    assert response.status_code == 303 and response.headers["Location"] == "/contact/?sent=1"
    assert stored() == before + 1
    output = app.test_cli_runner().invoke(args=["messages", "--limit", "1"]).output
    assert "kofi@example.com" in output and "there, friend." in output and "\x1b" not in output


@pytest.mark.parametrize("change", [
    {"name": ""}, {"email": "bad"}, {"topic": "other"}, {"message": "short"}, {"message": "x" * 5001},
])
def test_contact_validation(anon, change):
    before = stored()
    assert anon.post("/contact/", data={**CONTACT, **change}).status_code == 400
    assert stored() == before


def test_contact_honeypot_and_rate_limit(anon):
    before = stored()
    assert anon.post("/contact/", data={**CONTACT, "website": "spam"}).status_code == 303
    assert stored() == before
    codes = [anon.post("/contact/", data=CONTACT).status_code for _ in range(6)]
    assert codes == [303] * 5 + [429]


def test_contact_email_and_mail_failure(anon, monkeypatch):
    sent = []

    class Server:
        def __init__(self, host, port, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self, context=None):
            sent.append("tls")

        def login(self, user, password):
            sent.append("login")

        def send_message(self, mail):
            sent.append(mail)

    for name, value in zip(mailer.SETTINGS, ("smtp.test", "587", "from@test.com", "pw", "to@test.com")):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mailer.smtplib, "SMTP", Server)
    assert anon.post("/contact/", data={**CONTACT, "name": "Kofi\r\nBcc: x@y.z"}).status_code == 303
    mail = sent[-1]
    assert sent[:2] == ["tls", "login"] and mail["To"] == "to@test.com" and mail["Bcc"] is None

    def broken(*args, **kwargs):
        raise OSError("down")

    monkeypatch.setattr(mailer.smtplib, "SMTP", broken)
    before = stored()
    assert anon.post("/contact/", data=CONTACT).status_code == 303
    assert stored() == before + 1


# ------------------------------------------------------------------ CSRF and headers


@pytest.fixture
def csrf_on():
    app.config["WTF_CSRF_ENABLED"] = True
    yield
    app.config["WTF_CSRF_ENABLED"] = False


@pytest.mark.parametrize("path", [
    "/upload/", "/login/", "/signup/", "/logout/", "/contact/", "/set/abc/lesson/", "/set/abc/delete/",
])
def test_posts_without_a_token_are_refused(csrf_on, client, path):
    response = client.post(path, data=CONTACT)
    assert response.status_code == 400 and b"could not be verified" in response.data


def test_token_works_over_https(csrf_on, anon):
    base = "https://localhost"
    page = anon.get("/login/", base_url=base).data.decode()
    token = re.search(r"value=([^>]+)>", page).group(1)
    data = {"email": "nobody@example.com", "password": "whatever1", "csrf_token": token}
    response = anon.post("/login/", data=data, base_url=base, headers={"Referer": base + "/login/"})
    assert response.status_code == 401
    assert anon.get("/set/x/quiz/").headers["Referrer-Policy"] == "same-origin"


# ------------------------------------------------------------------ migrations


def test_upgrade_of_a_database_that_already_has_sets(tmp_path):
    path = tmp_path / "existing.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{path}"}

    def flask_db(*args):
        subprocess.run([sys.executable, "-m", "flask", "--app", "app", "db", *args],
                       cwd=ROOT, env=env, check=True, capture_output=True)

    flask_db("upgrade", "b7c1e4a9d2f0")
    con = sqlite3.connect(path)
    con.execute("insert into study_sets (id, token, title, difficulty, created_at) "
                "values (1, 'tok', 'Old set', 'phd', '2026-01-01 00:00:00')")
    con.execute("insert into questions (set_id, number, data) values (1, 1, '{}')")
    con.execute("insert into flashcards (set_id, number, data) values (1, 1, '{}')")
    con.commit()
    con.close()
    flask_db("upgrade")
    flask_db("check")

    def counts():
        con = sqlite3.connect(path)
        rows = [con.execute(f"select count(*) from {t}").fetchone()[0]
                for t in ("study_sets", "questions", "flashcards")]
        con.close()
        return rows

    assert counts() == [1, 1, 1]
    flask_db("downgrade", "b7c1e4a9d2f0")
    assert counts() == [1, 1, 1]
    flask_db("upgrade")
    assert counts() == [1, 1, 1]


# ------------------------------------------------------------------ hardening


@pytest.mark.parametrize("email", ["a\x00@example.com", "a\x1b@example.com"])
def test_control_characters_in_email_are_refused(anon, email):
    assert not accounts.valid_email(email)
    assert signup(anon, email=email).status_code == 400
    assert anon.post("/contact/", data={**CONTACT, "email": email}).status_code == 400
    assert anon.post("/login/", data={"email": email, "password": "whatever1"}).status_code == 401


def test_set_deleted_while_its_lesson_is_written(client, monkeypatch):
    token = make_set(client, monkeypatch)
    with app.app_context():
        set_id = db.session.execute(db.select(StudySet.id).filter_by(token=token)).scalar_one()

    def generate(*args):
        with db.engine.begin() as connection:  # as another request would
            connection.execute(db.delete(StudySet).where(StudySet.id == set_id))
        return LESSON

    monkeypatch.setattr(generator, "generate_lesson", generate)
    assert client.post(f"/set/{token}/lesson/").status_code == 404
    with app.app_context():
        assert not db.session.execute(db.select(Lesson).filter_by(set_id=set_id)).all()


def test_real_templates_render_and_post_forms_carry_a_token(client, anon, monkeypatch):
    token = make_set(client, monkeypatch)
    monkeypatch.setattr(app.jinja_env, "loader", app.create_global_jinja_loader())
    app.jinja_env.cache.clear()
    pages = ["/", "/about/", "/features/", "/how-it-works/", "/use-cases/", "/faq/", "/help/",
             "/privacy/", "/terms/", "/contact/", "/contact/?sent=1", "/creator/", "/signup/",
             "/login/", "/upload/", "/library/", "/account/", "/nope"]
    pages += [f"/set/{token}/{view}/" for view in ("quiz", "flashcards", "lesson")]
    try:
        mock_api(monkeypatch, FakeResponse(data=LESSON))
        for stage in ("before the lesson", "with the lesson"):
            for who in (client, anon):
                for path in pages:
                    response = who.get(path, follow_redirects=True)
                    assert response.status_code == (404 if response.request.path == "/nope"
                                                    or (response.request.path.startswith("/set/")
                                                        and (who is anon or (stage == "before the lesson"
                                                             and path.endswith("/lesson/"))))
                                                    else 200), (stage, path)
                    for form in re.findall(r'<form[^>]*method="post".*?</form>', response.data.decode(), re.S):
                        assert 'name="csrf_token"' in form, path
            client.post(f"/set/{token}/lesson/")
    finally:
        app.jinja_env.cache.clear()


# ------------------------------------------------------------ Google and Apple


def google_on(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-1")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret-1")


def id_token(**claims):
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{body}.signature"


def google_round_trip(client, monkeypatch, email, sub="g-1", query="", **changes):
    """Start the flow, then answer the token exchange with an ID token."""
    start = client.get("/auth/google/" + query)
    assert start.status_code == 302
    sent = parse_qs(urlsplit(start.headers["Location"]).query)
    claims = {"iss": "https://accounts.google.com", "aud": "client-1", "exp": time.time() + 60,
              "nonce": sent["nonce"][0], "sub": sub, "email": email, "email_verified": True,
              "name": "Ada Lovelace", **changes}

    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"id_token": id_token(**claims)}

    monkeypatch.setattr(oauth.requests, "post", lambda *a, **k: Reply())
    return client.get(f"/auth/google/callback?code=abc&state={sent['state'][0]}")


def test_social_buttons_are_hidden_until_configured(anon, monkeypatch):
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    assert anon.get("/auth/google/").status_code == 404
    google_on(monkeypatch)
    assert anon.get("/auth/google/").status_code == 302
    assert oauth.configured() == ["google"]


def test_google_sign_in_creates_and_reuses_an_account(anon, monkeypatch):
    google_on(monkeypatch)
    reply = google_round_trip(anon, monkeypatch, "ada@example.com", query="?next=/upload/")
    assert reply.status_code == 303 and reply.headers["Location"].endswith("/upload/")
    assert google_round_trip(app.test_client(), monkeypatch, "ada@example.com").status_code == 303
    with app.app_context():
        users = db.session.execute(db.select(User).filter_by(email="ada@example.com")).scalars().all()
        assert len(users) == 1 and users[0].oauth_sub == "g-1"
        assert not accounts.password_matches(users[0], "!")


@pytest.mark.parametrize("changes", [
    {"aud": "someone-else"}, {"iss": "https://evil.example"}, {"exp": 1},
    {"nonce": "wrong"}, {"email_verified": False},
])
def test_google_rejects_bad_id_tokens(anon, monkeypatch, changes):
    google_on(monkeypatch)
    reply = google_round_trip(anon, monkeypatch, "bad@example.com", sub="g-bad", **changes)
    assert reply.status_code == 400
    with app.app_context():
        assert not db.session.execute(db.select(User.id).filter_by(email="bad@example.com")).first()


def test_google_callback_needs_matching_state(anon, monkeypatch):
    google_on(monkeypatch)
    anon.get("/auth/google/")
    assert anon.get("/auth/google/callback?code=abc&state=forged").status_code == 400
    assert app.test_client().get("/auth/google/callback?code=abc&state=x").status_code == 400


def test_google_cannot_take_over_a_password_account_until_password_is_shown(monkeypatch):
    google_on(monkeypatch)
    existing = signed_in_client()
    browser = app.test_client()
    reply = google_round_trip(browser, monkeypatch, existing.email, sub="g-link")
    assert reply.status_code == 400 and b"Log in with your password once" in reply.data
    assert browser.get("/library/").status_code == 302
    login = browser.post("/login/", data={"email": existing.email, "password": "correct horse"})
    assert login.status_code == 303
    assert google_round_trip(app.test_client(), monkeypatch, existing.email, sub="g-link").status_code == 303


def test_apple_client_secret_is_signed_with_the_key(monkeypatch):
    pytest.importorskip("cryptography")  # installed on Linux only
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    for name, value in (("APPLE_CLIENT_ID", "com.example.web"), ("APPLE_TEAM_ID", "TEAM"),
                        ("APPLE_KEY_ID", "KEY"), ("APPLE_PRIVATE_KEY", pem.replace("\n", "\\n"))):
        monkeypatch.setenv(name, value)
    head, body, signature = oauth.apple_client_secret().split(".")
    raw = base64.urlsafe_b64decode(signature + "==")
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(der, f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))


# ------------------------------------------------------------ profile and account


@pytest.mark.parametrize("data", [
    {"password_confirm": "different one"}, {"study_level": ""}, {"study_level": "wizard"}, {"accept_terms": ""},
])
def test_signup_needs_the_new_fields(anon, data):
    assert signup(anon, **data).status_code == 400


def test_signup_saves_profile(anon):
    assert signup(anon, email="profile@example.com", institution="KNUST", country="Ghana").status_code == 303
    with app.app_context():
        user = db.session.execute(db.select(User).filter_by(email="profile@example.com")).scalar_one()
        assert (user.study_level, user.institution, user.country) == ("phd", "KNUST", "Ghana")
    assert b"KNUST" in anon.get("/account/").data


def test_account_needs_login(anon):
    assert anon.get("/account/").status_code == 302


def test_change_password_needs_the_current_one():
    client = signed_in_client()
    new = {"action": "password", "password": "another secret", "password_confirm": "another secret"}
    assert client.post("/account/", data={**new, "current_password": "wrong one"}).status_code == 401
    assert client.post("/account/", data={**new, "current_password": "correct horse"}).status_code == 303
    login = app.test_client().post("/login/", data={"email": client.email, "password": "another secret"})
    assert login.status_code == 303


def test_delete_account_removes_only_that_users_sets():
    leaving, staying = signed_in_client(), signed_in_client()
    with app.app_context():
        for who in (leaving, staying):
            study_set = StudySet(title="t", difficulty="phd", user_id=who.user_id)
            study_set.questions = [Question(number=1, data={"stem": "s"})]
            db.session.add(study_set)
        db.session.commit()
    delete = {"action": "delete"}
    assert leaving.post("/account/", data={**delete, "current_password": "nope nope"}).status_code == 401
    assert leaving.post("/account/", data={**delete, "current_password": "correct horse"}).status_code == 303
    with app.app_context():
        owners = db.session.execute(db.select(StudySet.user_id)).scalars().all()
        assert leaving.user_id not in owners and staying.user_id in owners
        assert db.session.get(User, leaving.user_id) is None


def test_footer_year_follows_the_clock(monkeypatch):
    class NewYear(app_module.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2031, 1, 1, tzinfo=tz)

    monkeypatch.setattr(app_module, "datetime", NewYear)
    with app.test_request_context():
        assert app_module.copyright_year() == {"current_year": 2031}


# ------------------------------------------------------------ levels and bot check


def test_three_levels_and_old_sets_still_work():
    assert generator.CHOICES == ("easy", "medium", "hard")
    for level in generator.CHOICES:
        assert generator.quiz_prompt(5, level)
    assert generator.LEVELS["phd"] is generator.LEVELS["hard"]
    assert generator.LEVELS["masters"] is generator.LEVELS["medium"]


def turnstile_on(monkeypatch, success):
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "site")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "secret")

    class Reply:
        def json(self):
            return {"success": success}

    monkeypatch.setattr(turnstile.requests, "post", lambda *a, **k: Reply())


def test_bot_check_blocks_and_allows_signup(anon, monkeypatch):
    turnstile_on(monkeypatch, False)
    assert signup(anon, **{"cf-turnstile-response": "t"}).status_code == 400
    turnstile_on(monkeypatch, True)
    assert signup(anon).status_code == 400  # no token at all
    assert signup(anon, **{"cf-turnstile-response": "t"}).status_code == 303


def test_bot_check_covers_login_contact_and_upload(anon, client, monkeypatch):
    turnstile_on(monkeypatch, False)
    login = {"email": "a@example.com", "password": "whatever1", "cf-turnstile-response": "t"}
    assert anon.post("/login/", data=login).status_code == 400
    message = {"name": "A", "email": "a@example.com", "topic": "general",
               "message": "A long enough message.", "cf-turnstile-response": "t"}
    assert anon.post("/contact/", data=message).status_code == 400
    assert post_text(client, **{"cf-turnstile-response": "t"}).status_code == 400


# ------------------------------------------------------------------------------ admin

ADMIN_PAGES = ("/admin/", "/admin/users/", "/admin/users.csv", "/admin/sets/",
               "/admin/messages/", "/admin/messages.csv", "/admin/activity/", "/admin/system/")


@pytest.fixture
def real_templates(monkeypatch):
    monkeypatch.setattr(app.jinja_env, "loader", app.create_global_jinja_loader())
    app.jinja_env.cache.clear()
    yield
    app.jinja_env.cache.clear()


def admin_client():
    client = signed_in_client()
    result = app.test_cli_runner().invoke(args=["make-admin", client.email])
    assert result.exit_code == 0, result.output
    return client


def fetch(model, ident):
    with app.app_context():
        return db.session.get(model, ident)


def test_admin_is_hidden_from_everyone_else(client, anon):
    for path in ADMIN_PAGES:
        assert client.get(path).status_code == 404
        assert "/login/" in anon.get(path).headers["Location"]
    other = signed_in_client()
    assert client.post(f"/admin/users/{other.user_id}/", data={"action": "delete"}).status_code == 404
    assert client.post("/admin/system/", data={}).status_code == 404


def test_admin_pages_render(real_templates):
    boss, person = admin_client(), signed_in_client()
    with app.app_context():
        db.session.add(StudySet(user_id=person.user_id, title="<b>Tariffs</b>", difficulty="hard"))
        db.session.add(ContactMessage(name="Ann", email="ann@example.com", topic="bug", message="It broke badly."))
        db.session.commit()
    for path in (*ADMIN_PAGES, f"/admin/users/{person.user_id}/", "/admin/users/?q=%25&show=admins"):
        response = boss.get(path)
        assert response.status_code == 200, path
        assert b"<b>Tariffs" not in response.data
    assert b"It broke badly." in boss.get("/admin/messages/").data
    assert boss.get("/admin/users/999999/").status_code == 404


def test_suspending_ends_the_session_and_blocks_login(real_templates):
    boss, person = admin_client(), signed_in_client()
    url = f"/admin/users/{person.user_id}/"
    assert boss.post(url, data={"action": "suspend"}).status_code == 303
    assert "/login/" in person.get("/library/").headers["Location"]
    login = {"email": person.email, "password": "correct horse"}
    assert app.test_client().post("/login/", data=login).status_code == 403
    boss.post(url, data={"action": "restore"})
    assert app.test_client().post("/login/", data=login).status_code == 303


def test_temporary_password_and_delete(real_templates):
    boss, person = admin_client(), signed_in_client()
    url = f"/admin/users/{person.user_id}/"
    page = boss.post(url, data={"action": "password"}).get_data(as_text=True)
    temporary = page.split('<code class="secret">')[1].split("<")[0]
    assert app.test_client().post("/login/", data={"email": person.email, "password": temporary}).status_code == 303
    assert boss.post(url, data={"action": "delete", "confirm_email": "no@example.com"}).status_code == 400
    assert boss.post(url, data={"action": "delete", "confirm_email": person.email}).status_code == 303
    assert fetch(User, person.user_id) is None


def test_admins_cannot_lock_themselves_or_each_other_out(real_templates):
    boss, other = admin_client(), admin_client()
    for action in ("suspend", "demote", "delete"):
        assert boss.post(f"/admin/users/{boss.user_id}/", data={"action": action}).status_code == 400
    assert boss.post(f"/admin/users/{other.user_id}/", data={"action": "delete"}).status_code == 400


def test_site_switches(real_templates):
    boss = admin_client()
    try:
        assert boss.post("/admin/system/", data={"announcement": "Back <soon>"}).status_code == 303
        assert b"Back &lt;soon&gt;" in app.test_client().get("/about/").data
        assert app.test_client().get("/signup/").status_code == 403
        assert post_text(boss).status_code == 503
    finally:
        boss.post("/admin/system/", data={"signups_open": "1", "generation_enabled": "1"})
    assert app.test_client().get("/signup/").status_code == 200


def test_turnstile_keys_are_saved_only_when_they_work(real_templates, monkeypatch):
    boss = admin_client()
    data = {"action": "save", "site_key": "site-abc", "secret_key": "secret-xyz", "cf-turnstile-response": "t"}
    try:
        monkeypatch.setattr(turnstile, "verify", lambda *args: False)
        assert boss.post("/admin/system/turnstile/", data=data).status_code == 400
        assert b"cf-turnstile" not in app.test_client().get("/login/").data

        monkeypatch.setattr(turnstile, "verify", lambda secret, token, address: secret == "secret-xyz")
        assert boss.post("/admin/system/turnstile/", data=data).status_code == 303
        assert b'data-sitekey="site-abc"' in app.test_client().get("/login/").data
        for path in ("/admin/system/", "/admin/activity/"):
            assert b"secret-xyz" not in boss.get(path).data
    finally:
        assert app.test_cli_runner().invoke(args=["turnstile-off"]).exit_code == 0
    assert b"cf-turnstile" not in app.test_client().get("/login/").data
