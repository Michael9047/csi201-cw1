"""Validate the complete bank before the listening socket is opened."""
import json
import re
from pathlib import Path

from protocol import reject_constant

MAX_FILE_BYTES = 1_000_000
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,32}")
LETTERS = "ABCD"


def check(value, condition, path, expected):
    if not condition:
        raise ValueError(f"{path}: expected {expected}")
    return value


def obj(value, path):
    return check(value, isinstance(value, dict), path, "an object")


def array(value, low, high, path):
    return check(value, isinstance(value, list) and low <= len(value) <= high,
                 path, f"an array of {low} to {high} items")


def integer(value, low, high, path):
    return check(value, type(value) is int and low <= value <= high,
                 path, f"an integer in {low}..{high}")


def string(value, low, high, path, visible=True):
    valid = isinstance(value, str) and low <= len(value) <= high
    if valid:
        valid = all(not 0xD800 <= ord(char) <= 0xDFFF for char in value)
    if valid and visible:
        valid = all(char.isprintable() for char in value)
        valid = valid and (not value or bool(value.strip()))
    return check(value, valid, path, f"a string of {low} to {high} characters")


def identifier(value, seen, path):
    check(value, isinstance(value, str) and IDENTIFIER.fullmatch(value),
          path, "1 to 32 ASCII letters, digits, underscores or hyphens")
    if value in seen:
        raise ValueError(f"{path}: duplicate identifier {value!r}")
    seen.add(value)
    return value


def load_bank(path):
    with Path(path).open("rb") as source:
        raw = source.read(MAX_FILE_BYTES + 1)
    if not 1 <= len(raw) <= MAX_FILE_BYTES:
        raise ValueError("file must contain 1 to 1,000,000 bytes")
    root = obj(json.loads(raw.decode("utf-8-sig"),
                          parse_constant=reject_constant), "root")
    integer(root.get("schema_version"), 1, 1, "schema_version")
    quizzes = array(root.get("quizzes"), 1, 20, "quizzes")
    quiz_ids, question_ids = set(), set()
    bank = {}
    for index, item in enumerate(quizzes):
        label = f"quizzes[{index}]"
        quiz = obj(item, label)
        quiz_id = identifier(quiz.get("quiz_id"), quiz_ids, f"{label}.quiz_id")
        title = string(quiz.get("title"), 1, 100, f"{label}.title")
        description = string(quiz.get("description"), 0, 300,
                             f"{label}.description")
        questions = array(quiz.get("questions"), 5, 50, f"{label}.questions")
        bank[quiz_id] = {
            "quiz_id": quiz_id,
            "title": title,
            "description": description,
            "questions": [
                validate_question(question, question_ids, f"{label}.questions[{n}]")
                for n, question in enumerate(questions)
            ],
        }
    return bank


def validate_question(item, seen, path):
    question = obj(item, path)
    question_id = identifier(question.get("question_id"), seen, f"{path}.question_id")
    text = string(question.get("text"), 1, 500, f"{path}.text")
    options = obj(question.get("options"), f"{path}.options")
    check(options, set(options) == set(LETTERS), f"{path}.options", "keys A, B, C, D")
    answer = question.get("answer")
    check(answer, isinstance(answer, str) and answer in tuple(LETTERS),
          f"{path}.answer", "A, B, C or D")
    return {
        "question_id": question_id,
        "text": text,
        "options": {
            key: string(options[key], 1, 200, f"{path}.options.{key}", visible=False)
            for key in LETTERS
        },
        "answer": answer,
        "time_limit": integer(question.get("time_limit"), 5, 60, f"{path}.time_limit"),
        "points": integer(question.get("points"), 1, 1000, f"{path}.points"),
    }
