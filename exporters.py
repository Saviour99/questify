"""Downloadable copies of a study set."""
import csv
import io
import re
import unicodedata

_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff0b", "\uff0d", "\uff20")


def _cell(value):
    """Stop spreadsheets treating model or user text as a formula."""
    text = str(value)
    if text.startswith(_FORMULA_STARTS) or text.lstrip().startswith(_FORMULA_STARTS):
        return "'" + text
    return text


def _csv(rows):
    out = io.StringIO()
    csv.writer(out).writerows([_cell(v) for v in row] for row in rows)
    return out.getvalue()


def quiz_csv(study_set, questions):
    rows = [["number", "question", "option_a", "option_b", "option_c", "option_d",
             "correct_answer", "explanation", "topic", "cognitive_level"]]
    for q in questions:
        rows.append([q["number"], q["stem"], *q["options"], "ABCD"[q["answer_index"]],
                     q["explanation"], q["topic"], q["cognitive_level"]])
    return "\ufeff" + _csv(rows)  # the BOM makes Excel read UTF-8


def cards_csv(study_set, cards):
    # Two columns and no header row, so Anki and Quizlet import every line as a card.
    return _csv([card["front"], card["back"]] for card in cards)


def _gift(text):
    text = re.sub(r"([\\~=#{}:])", r"\\\1", str(text))
    # A real newline could end the question or start a comment.
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")


def quiz_gift(study_set, questions):
    """Moodle's GIFT import format."""
    blocks = []
    for q in questions:
        lines = [f"::Question {q['number']}::[plain]{_gift(q['stem'])} {{"]
        for index, (option, why) in enumerate(zip(q["options"], q["option_rationales"])):
            marker = "=" if index == q["answer_index"] else "~"
            lines.append(f"\t{marker}{_gift(option)}#{_gift(why)}")
        lines.append(f"\t####{_gift(q['explanation'])}")
        lines.append("}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


# format -> (builder, needs, filename suffix, mimetype)
FORMATS = {
    "quiz-csv": (quiz_csv, "questions", "quiz.csv", "text/csv"),
    "quiz-gift": (quiz_gift, "questions", "quiz.gift.txt", "text/plain"),
    "cards-csv": (cards_csv, "cards", "flashcards.csv", "text/csv"),
}


def filename(title, suffix):
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9]+", "-", ascii_title).strip("-").lower()[:60]
    return f"{slug or 'study-set'}-{suffix}"
