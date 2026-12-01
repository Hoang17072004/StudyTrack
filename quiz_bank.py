import re
import secrets


_BANK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_QUESTION_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


class QuestionBankError(ValueError):
    """Raised when an uploaded question bank does not match the supported format."""


def validate_question_bank(payload):
    if not isinstance(payload, dict):
        raise QuestionBankError("The top-level JSON value must be an object.")

    bank_id = payload.get("id")
    title = payload.get("title")
    questions = payload.get("questions")
    if not isinstance(bank_id, str) or not _BANK_ID.fullmatch(bank_id):
        raise QuestionBankError(
            "The id must use lowercase letters, numbers, and hyphens."
        )
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 255:
        raise QuestionBankError("The title must contain 1 to 255 characters.")
    if not isinstance(questions, list) or not 1 <= len(questions) <= 1000:
        raise QuestionBankError("Provide between 1 and 1000 questions.")

    normalized_questions = []
    seen_ids = set()
    for position, question in enumerate(questions, start=1):
        if not isinstance(question, dict):
            raise QuestionBankError(f"Question {position} must be an object.")

        question_id = question.get("id")
        domain = question.get("domain")
        text = question.get("question")
        choices = question.get("choices")
        correct = question.get("correct")
        explanation = question.get("explanation", "")

        if (
            not isinstance(question_id, str)
            or not _QUESTION_ID.fullmatch(question_id)
            or question_id in seen_ids
        ):
            raise QuestionBankError(
                f"Question {position} has an invalid or duplicate id."
            )
        if not isinstance(domain, str) or not domain.strip() or len(domain) > 120:
            raise QuestionBankError(f"Question {position} has an invalid domain.")
        if not isinstance(text, str) or not text.strip() or len(text) > 5000:
            raise QuestionBankError(f"Question {position} has invalid question text.")
        if (
            not isinstance(choices, list)
            or not 2 <= len(choices) <= 10
            or any(
                not isinstance(choice, str)
                or not choice.strip()
                or len(choice) > 2000
                for choice in choices
            )
        ):
            raise QuestionBankError(
                f"Question {position} must have 2 to 10 non-empty choices."
            )
        if (
            not isinstance(correct, list)
            or not 1 <= len(correct) <= len(choices)
            or any(
                isinstance(index, bool)
                or not isinstance(index, int)
                or index < 0
                or index >= len(choices)
                for index in correct
            )
            or len(set(correct)) != len(correct)
        ):
            raise QuestionBankError(
                f"Question {position} has invalid correct-choice indexes."
            )
        if not isinstance(explanation, str) or len(explanation) > 5000:
            raise QuestionBankError(f"Question {position} has an invalid explanation.")

        seen_ids.add(question_id)
        normalized_questions.append(
            {
                "id": question_id,
                "domain": domain.strip(),
                "question": text.strip(),
                "choices": [choice.strip() for choice in choices],
                "correct": sorted(correct),
                "explanation": explanation.strip(),
            }
        )

    return {
        "id": bank_id,
        "title": title.strip(),
        "questions": normalized_questions,
    }


def score_answers(questions, answers):
    correct_count = 0
    by_domain = {}
    for index, question in enumerate(questions):
        selected = answers.get(str(index), [])
        is_correct = sorted(selected) == sorted(question["correct"])
        domain = question["domain"]
        stats = by_domain.setdefault(domain, {"correct": 0, "total": 0})
        stats["total"] += 1
        stats["correct"] += int(is_correct)
        correct_count += int(is_correct)

    total = len(questions)
    return {
        "correct_count": correct_count,
        "total_count": total,
        "score": round(correct_count / total * 1000) if total else 0,
        "by_domain": by_domain,
    }


def shuffle_question_choices(questions):
    randomized = []
    rng = secrets.SystemRandom()
    for question in questions:
        order = list(range(len(question["choices"])))
        rng.shuffle(order)
        remap = {original: position for position, original in enumerate(order)}
        randomized.append(
            {
                **question,
                "choices": [question["choices"][original] for original in order],
                "correct": sorted(remap[index] for index in question["correct"]),
            }
        )
    return randomized
