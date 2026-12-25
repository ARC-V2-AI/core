from __future__ import annotations

import random

from arc.code.terminal.game_window import make_hint, make_question


def test_waiting_game_questions_are_correct_and_non_negative():
    rng = random.Random(13)
    for _ in range(100):
        question = make_question(rng)
        left = question["left"]
        right = question["right"]
        operation = question["operation"]
        expected = (
            left + right if operation == "+"
            else left - right if operation == "-"
            else left * right
        )
        assert question["answer"] == expected
        assert question["answer"] >= 0


def test_waiting_game_hint_does_not_reveal_answer():
    question = {"left": 24, "right": 17, "operation": "+"}
    hint = make_hint(question)
    assert "tens and ones" in hint
    assert "41" not in hint
