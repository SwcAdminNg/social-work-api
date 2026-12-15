"""The AI quiz generator defaults to DeepSeek and survives a malformed question."""

import json

import pytest
from fastapi import HTTPException

from app.modules.course.assessment_ai import _validate_generation
from app.modules.course.content_dto import QuizAIGenerateRequestDTO


def question(text="Q", correct=(True, False), **extra):
    return {"text": text, "options": [{"text": f"o{i}", "is_correct": c} for i, c in enumerate(correct)], **extra}


def generate(*questions, count=10):
    return _validate_generation(json.dumps({"questions": list(questions)}), count, 2).questions


def test_deepseek_is_the_default():
    assert QuizAIGenerateRequestDTO(prompt="x").provider.value == "DEEPSEEK"


def test_only_the_malformed_questions_are_dropped():
    kept = generate(
        question("one", multi_answer_mode="NONE", order_index=None),
        question("no answer", correct=(False, False)),
        question("too few", correct=(True,)),
        {"options": []},
        "not a question",
        question("two", correct=(True, True)),
    )
    assert [(q.text, q.order_index, q.allow_multiple_answers) for q in kept] == [("one", 0, False), ("two", 1, True)]


@pytest.mark.parametrize("body", ['{"questions": []}', "[]", "{}", "not json", '{"questions": [{"text": ""}]}'])
def test_nothing_usable_is_an_error(body):
    with pytest.raises(HTTPException) as caught:
        _validate_generation(body, 10, 2)
    assert caught.value.status_code == 502


def test_the_reason_is_kept_when_every_question_is_bad():
    with pytest.raises(HTTPException, match="no correct answer"):
        generate(question(correct=(False, False)))
