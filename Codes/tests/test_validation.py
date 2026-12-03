import json
import tempfile
import unittest
import sys
import subprocess
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import load_questions

VALID = {
 "schema_version": 1,
 "quizzes": [{
  "quiz_id":"quiz_1", "title":"Test quiz", "description":"",
  "questions":[{
   "question_id":f"Q{i}", "text":"Question text",
   "options":{"A":"a","B":"b","C":"c","D":"d"},
   "answer":"A", "time_limit":5, "points":1
  } for i in range(1,6)]
 }]
}

class QuestionValidationTests(unittest.TestCase):
    def write(self, obj):
        f = tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False)
        json.dump(obj, f)
        f.close()
        self.addCleanup(lambda: Path(f.name).unlink(missing_ok=True))
        return f.name

    def test_valid_bank(self):
        self.assertEqual(len(load_questions(self.write(VALID))), 1)

    def test_non_printable_characters_in_bank_text_are_rejected(self):
        for field in ("title", "description", "text", "option"):
            for character in ("\t", "\n", "\r", "\x00", "\x1b", "\x7f", "\u200b", "\ud800"):
                data = json.loads(json.dumps(VALID))
                quiz = data["quizzes"][0]
                question = quiz["questions"][0]
                target = quiz if field in ("title", "description") else question
                key = field
                if field == "option":
                    target, key = question["options"], "A"
                target[key] = "Before" + character + "after"
                with self.subTest(field=field, character=repr(character)):
                    with self.assertRaises(ValueError):
                        load_questions(self.write(data))

    def test_printable_unicode_and_empty_description_remain_valid(self):
        data = json.loads(json.dumps(VALID))
        quiz = data["quizzes"][0]
        quiz["title"] = "中文 Quiz 😀"
        quiz["questions"][0]["text"] = "Which answer? 中文 😀"
        quiz["questions"][0]["options"]["A"] = "中文 answer 😀"
        self.assertEqual(load_questions(self.write(data)), data["quizzes"])
        quiz["description"] = "中文 description 😀"
        self.assertEqual(load_questions(self.write(data)), data["quizzes"])

    def test_non_printable_bank_fails_startup_before_readiness(self):
        data = json.loads(json.dumps(VALID))
        data["quizzes"][0]["title"] = "Invalid\tquiz"
        try:
            result = subprocess.run(
                [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "server.py"),
                 "--host", "127.0.0.1", "--port", "5000", "--questions", self.write(data)],
                capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired:
            self.fail("The server must reject a non-printable question bank and exit")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("QUESTION_BANK_ERROR", result.stdout + result.stderr)
        self.assertNotIn("SERVER_READY", result.stdout + result.stderr)

    def test_wrong_schema_version(self):
        data = dict(VALID)
        data["schema_version"] = 2
        with self.assertRaises(ValueError):
            load_questions(self.write(data))

    def test_too_few_questions(self):
        data = json.loads(json.dumps(VALID))
        data["quizzes"][0]["questions"].pop()
        with self.assertRaises(ValueError):
            load_questions(self.write(data))

    def test_options_must_be_exactly_four(self):
        data = json.loads(json.dumps(VALID))
        data["quizzes"][0]["questions"][0]["options"]["E"] = "extra"
        with self.assertRaises(ValueError):
            load_questions(self.write(data))

    def test_additional_fields_are_allowed(self):
        data = json.loads(json.dumps(VALID))
        data["future"] = {"enabled": True}
        data["quizzes"][0]["future"] = 1
        data["quizzes"][0]["questions"][0]["future"] = "allowed"
        self.assertEqual(len(load_questions(self.write(data))), 1)

    def test_boolean_is_not_a_schema_integer(self):
        for field in ("schema_version", "time_limit", "points"):
            data = json.loads(json.dumps(VALID))
            target = data if field == "schema_version" else data["quizzes"][0]["questions"][0]
            target[field] = True
            with self.subTest(field=field), self.assertRaises(ValueError):
                load_questions(self.write(data))

    def test_question_identifiers_are_unique_across_quizzes(self):
        data = json.loads(json.dumps(VALID))
        second = json.loads(json.dumps(data["quizzes"][0]))
        second["quiz_id"] = "quiz_2"
        data["quizzes"].append(second)
        with self.assertRaises(ValueError):
            load_questions(self.write(data))

    def test_out_of_range_question_values(self):
        for field, values in (("time_limit", (4, 61, 5.0)), ("points", (0, 1001, "100"))):
            for value in values:
                data = json.loads(json.dumps(VALID))
                data["quizzes"][0]["questions"][0][field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    load_questions(self.write(data))

    def test_missing_required_field(self):
        data = json.loads(json.dumps(VALID))
        del data["quizzes"][0]["description"]
        with self.assertRaises(ValueError):
            load_questions(self.write(data))

    def test_padding_cannot_bypass_string_length_limit(self):
        data = json.loads(json.dumps(VALID))
        data["quizzes"][0]["title"] = " " * 100 + "x"
        with self.assertRaises(ValueError):
            load_questions(self.write(data))

    def test_empty_and_oversized_files(self):
        for raw in (b"", b" " * (1024 * 1024 + 1)):
            with tempfile.NamedTemporaryFile("wb", suffix=".json") as stream:
                stream.write(raw)
                stream.flush()
                with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                    load_questions(stream.name)

    def test_non_json_numeric_constants_are_rejected(self):
        data = json.loads(json.dumps(VALID))
        data["extra"] = float("nan")
        with self.assertRaises(ValueError):
            load_questions(self.write(data))

if __name__ == "__main__":
    unittest.main()
