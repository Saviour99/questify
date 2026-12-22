"""Backend tests. The Gemini HTTP call is always mocked; no key or network needed."""
import io
import json
import os
import sys
import tempfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

# Set before importing the app, so a developer's .env (and real database) is never used.
_db_dir = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_db_dir, "test.db")
os.environ["GEMINI_API_KEY"] = "test-key"
os.environ["GEMINI_MODEL"] = "gemini-3.6-flash"

import requests  # noqa: E402
from docx import Document  # noqa: E402
from flask_migrate import upgrade  # noqa: E402
from jinja2 import DictLoader  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.util import Inches  # noqa: E402
from pypdf import PdfWriter  # noqa: E402

import app as app_module  # noqa: E402
import extraction  # noqa: E402
import gemini  # noqa: E402
import generator  # noqa: E402
from models import StudySet, db  # noqa: E402

app = app_module.app
TEXT = "Opportunity cost and marginal analysis govern rational allocation decisions. " * 12

# Minimal stand-ins so backend tests do not depend on the real templates.
TEMPLATES = {
    "index.html": "home",
    "about.html": "about",
    "contact.html": "contact",
    "creator.html": "creator",
    "upload.html": "upload {{ max_upload_mb }} {{ error or '' }} {{ form.get('difficulty', '') }}",
    "quiz.html": "{{ study_set.title }} {{ study_set.notice or '' }}"
    "{% for q in questions %}[{{ q['number'] }}|{{ q['stem'] }}|{{ q['options'][q['answer_index']] }}]{% endfor %}",
    "flashcards.html": "{{ error or '' }}{% for c in cards %}[{{ c['front'] }}]{% endfor %}",
    "lesson.html": "{{ lesson['title'] }}{% for s in lesson['sections'] %}{{ s['heading'] }}{% endfor %}",
    "error.html": "error {{ code }} {{ message }}",
}


@pytest.fixture(scope="session", autouse=True)
def schema():
    app.config["TESTING"] = True
    app.jinja_env.loader = DictLoader(TEMPLATES)
    with app.app_context():
        upgrade()


@pytest.fixture(autouse=True)
def reset():
    app_module.limiter.reset()


@pytest.fixture
def client():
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
    assert client.get("/admin/").headers["Location"] == "/creator/"
    assert client.get("/mcqs/").headers["Location"] == "/upload/"
    assert client.get("/healthz").data == b"ok"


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
        result, length_cue = generator.validate_question(question(1), "masters")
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
    assert generator.validate_question(question(1, **changes), "masters") is None


def test_source_references_are_rejected_but_subject_wording_is_not():
    bad = "In the lecture, which mechanism was said to dominate the market outcome here?"
    assert generator.validate_question(question(1, stem=bad), "masters") is None
    fine = "A beam cracks where stress in the material concentrates. Which mechanism explains it?"
    assert generator.validate_question(question(1, stem=fine), "masters") is not None


def test_length_cue_is_flagged():
    long = {"text": "Right, because " + "of many carefully qualified conditions " * 4, "rationale": "r"}
    assert generator.validate_question(question(1, correct_option=long), "phd")[1] is True


def test_prompt_levels_differ():
    masters, phd = generator.quiz_prompt(5, "masters"), generator.quiz_prompt(5, "phd")
    assert "boundary condition" in phd and "boundary condition" not in masters
    levels = generator.quiz_schema("phd")["properties"]["questions"]["items"]["properties"]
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
    response = post_text(client, difficulty="phd")
    assert response.status_code == 429 and b"quota" in response.data and b"phd" in response.data
    assert len(calls) == 3
    mock_api(monkeypatch, requests.Timeout())
    assert b"too long" in post_text(client).data
    mock_api(monkeypatch, requests.ConnectionError())
    assert post_text(client).status_code == 502
    with app.app_context():
        assert not db.session.execute(db.select(StudySet).filter_by(difficulty="phd")).all()


def test_rate_limit(client, monkeypatch):
    mock_api(monkeypatch, questions(5))
    codes = [post_text(client).status_code for _ in range(6)]
    assert codes == [303] * 5 + [429]


@pytest.mark.parametrize("data", [
    {"num_questions": "7"}, {"difficulty": "easy"}, {"mode": "x"}, {"text": ""}, {"text": "too short"},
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
