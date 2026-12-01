import json
import unittest
from pathlib import Path

from quiz_bank import (
    QuestionBankError,
    score_answers,
    shuffle_question_choices,
    validate_question_bank,
)


ROOT = Path(__file__).resolve().parents[1]


class QuestionBankTests(unittest.TestCase):
    def test_sc300_sample_bank_is_uploadable(self):
        sample_path = ROOT / "data" / "sc-300-sample.json"
        bank = validate_question_bank(
            json.loads(sample_path.read_text(encoding="utf-8"))
        )

        self.assertEqual(bank["id"], "sc-300")
        self.assertEqual(len(bank["questions"]), 5)
        self.assertEqual(bank["questions"][3]["correct"], [0, 2])

    def test_rejects_correct_answer_index_outside_choices(self):
        invalid = {
            "id": "sc-300",
            "title": "SC-300",
            "questions": [
                {
                    "id": "q1",
                    "domain": "Identity",
                    "question": "Select one.",
                    "choices": ["A", "B"],
                    "correct": [2],
                }
            ],
        }

        with self.assertRaises(QuestionBankError):
            validate_question_bank(invalid)

    def test_multiple_answer_question_requires_every_correct_choice(self):
        questions = [
            {
                "id": "q1",
                "domain": "Identity",
                "question": "Select both.",
                "choices": ["A", "B", "C"],
                "correct": [0, 2],
                "explanation": "",
            }
        ]

        exact = score_answers(questions, {"0": [0, 2]})
        partial = score_answers(questions, {"0": [0]})

        self.assertEqual(exact["correct_count"], 1)
        self.assertEqual(exact["score"], 1000)
        self.assertEqual(partial["correct_count"], 0)
        self.assertEqual(partial["score"], 0)

    def test_shuffling_choices_preserves_the_correct_choice_text(self):
        question = {
            "id": "q1",
            "domain": "Identity",
            "question": "Select both.",
            "choices": ["A", "B", "C", "D"],
            "correct": [1, 3],
            "explanation": "",
        }

        shuffled = shuffle_question_choices([question])[0]
        correct_text = {shuffled["choices"][index] for index in shuffled["correct"]}

        self.assertEqual(correct_text, {"B", "D"})
        self.assertEqual(question["choices"], ["A", "B", "C", "D"])


if __name__ == "__main__":
    unittest.main()
