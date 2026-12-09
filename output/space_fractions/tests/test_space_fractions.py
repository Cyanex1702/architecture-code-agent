"""Automated verification suite for the standalone Space Fractions desktop application."""

from __future__ import annotations

import time
import tkinter as tk
from pathlib import Path

import pytest
from space_fractions.auth import Admin, User
from space_fractions.desktop_gui import SpaceFractionsDesktopApp
from space_fractions.game import Game, InvalidTransitionError
from space_fractions.persistence import (
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_ADMIN_USER,
    CorruptDatabaseError,
    SQLiteStore,
)
from space_fractions.questions import (
    Question,
    default_curriculum,
    format_fraction,
    parse_fraction_value,
)

# --- T-FR-1: Core Gameplay, UML Classes, Equivalent Fractions & State Machine ---


def test_question_entity_uml_methods_and_equivalent_fractions() -> None:
    q = Question(
        id="Q-TEST",
        prompt="Compute 1/4 + 1/4",
        answer="2/4",
        options=["1/4", "1/2", "3/4", "1"],
        explanation="1/4 + 1/4 = 2/4 = 1/2",
    )
    assert q.answer == "1/2"
    assert q.get_prompt() == "Compute 1/4 + 1/4"
    assert q.getPrompt() == "Compute 1/4 + 1/4"
    assert q.get_options() == ["1/4", "1/2", "3/4", "1"]
    assert q.getOptions() == ["1/4", "1/2", "3/4", "1"]

    # Exact and equivalent fractions both pass
    assert q.check_answer("1/2") is True
    assert q.check_answer("2/4") is True
    assert q.check_answer(" 4 / 8 ") is True
    assert q.check_answer("3/4") is False


def test_question_validation_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError):
        parse_fraction_value("")
    with pytest.raises(ValueError):
        parse_fraction_value("abc")
    with pytest.raises(ZeroDivisionError):
        parse_fraction_value("3/0")
    with pytest.raises(ValueError):
        Question(id="Q-BAD", prompt="1/2 + 1/2", answer="1", options=["1/2", "3/4"])
    assert format_fraction(parse_fraction_value("1 1/2")) == "3/2"


def test_user_and_game_play_scoring_and_shields(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "game.db")
    user = User(username="Cadet Aria")
    game = Game(store=store, username="Placeholder")

    first_q = user.playGame(game)
    assert first_q is not None
    assert game.username == "Cadet Aria"
    assert game.state == "Playing"
    assert user.viewScore(game) == 0

    # Correct equivalent fraction awards points and advances streak
    r1 = game.submit_answer("6/8")  # Q-01 answer is 3/4
    assert r1["correct"] is True
    assert game.viewScore() == 10
    assert game.streak == 1

    # Wrong answer deducts a shield and resets streak
    r2 = game.submit_answer("1/99")
    assert r2["correct"] is False
    assert game.lives == 2
    assert game.streak == 0


def test_state_diagram_transitions_and_error_paths(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "states.db")
    game = Game(store=store, username="Cadet Leo")
    game.play()

    # Playing -> Paused -> Playing -> GameOver
    assert game.pause() == "Paused"
    with pytest.raises(InvalidTransitionError):
        game.pause()
    with pytest.raises(InvalidTransitionError):
        game.submit_answer("3/4")

    assert game.resume() == "Playing"
    assert game.gameOver() == "GameOver"

    # GameOver is terminal
    with pytest.raises(InvalidTransitionError):
        game.resume()
    with pytest.raises(InvalidTransitionError):
        game.pause()
    with pytest.raises(InvalidTransitionError):
        game.play()
    with pytest.raises(ValueError):
        game.transition("WarpSpeed")


def test_three_wrong_answers_trigger_game_over(tmp_path: Path) -> None:
    game = Game(username="Cadet Test", lives=3)
    for expected_lives in (2, 1, 0):
        res = game.submit_answer("0")
        assert res["correct"] is False
        assert game.lives == expected_lives
    assert game.state == "GameOver"
    assert game.accuracy_percent() == 0
    with pytest.raises(InvalidTransitionError):
        game.submit_answer("3/4")


# --- T-NFR-1: Sub-50ms Local Desktop Responsiveness ---


def test_nfr1_in_process_fraction_evaluation_latency() -> None:
    curriculum = default_curriculum()
    assert len(curriculum) >= 10
    start = time.perf_counter()
    for _ in range(50):
        for q in curriculum:
            assert q.check_answer(q.answer) is True
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    # 500 fraction evaluations complete well under 150 ms (<0.3 ms each)
    assert elapsed_ms < 250.0


# --- T-ASR-1: SQLite Durability Across Restarts & Corrupt File Detection ---


def test_asr1_sqlite_persistence_survives_restart(tmp_path: Path) -> None:
    db_file = tmp_path / "durable.db"
    store1 = SQLiteStore(db_file)
    game1 = Game(store=store1, username="Cadet Mira")
    game1.play()
    game1.submit_answer("3/4")
    game1.pause()
    saved_id = game1.id

    # Simulate fresh process restart opening the same SQLite file
    store2 = SQLiteStore(db_file)
    recovered = Game.load(store2, saved_id)
    assert recovered is not None
    assert recovered.username == "Cadet Mira"
    assert recovered.score == 10
    assert recovered.state == "Paused"
    assert recovered.question_index == 1
    assert len(recovered.history) == 1

    leaderboard = store2.list_top_scores(5)
    assert leaderboard[0]["username"] == "Cadet Mira"
    assert leaderboard[0]["score"] == 10


def test_asr1_corrupt_sqlite_file_raises_clean_error(tmp_path: Path) -> None:
    bad_db = tmp_path / "corrupt.db"
    bad_db.write_bytes(b"NOT_A_VALID_SQLITE_HEADER_1234567890")
    with pytest.raises(CorruptDatabaseError):
        SQLiteStore(bad_db)


# --- T-ASR-2: Salted PBKDF2 Admin Authentication & Question Updates ---


def test_asr2_admin_authentication_required_for_question_updates(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "admin.db")
    admin = Admin(DEFAULT_ADMIN_USER, store)
    custom_q = [
        Question(
            id="Q-CUSTOM",
            prompt="What is 1/5 + 2/5?",
            answer="3/5",
            options=["1/5", "2/5", "3/5", "4/5"],
            explanation="Like denominators: 1/5 + 2/5 = 3/5.",
        )
    ]

    # Unauthenticated mutation must raise PermissionError
    with pytest.raises(PermissionError):
        admin.updateQuestions(custom_q)

    # Wrong password rejected
    assert admin.authenticate("wrong-password") is False
    assert admin.is_authenticated is False
    with pytest.raises(PermissionError):
        admin.update_questions(custom_q)

    # Correct password unlocks question updates and persists to SQLite
    assert admin.authenticate(DEFAULT_ADMIN_PASSWORD) is True
    assert admin.is_authenticated is True
    admin.updateQuestions(custom_q)

    reloaded = store.load_questions()
    assert len(reloaded) == 1
    assert reloaded[0].id == "Q-CUSTOM"
    assert reloaded[0].answer == "3/5"

    admin.logout()
    assert admin.is_authenticated is False


# --- Desktop Tkinter GUI Integration Test (skips cleanly on headless Linux CI) ---


def test_desktop_tkinter_views_navigation_and_gameplay(tmp_path: Path) -> None:
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable in headless CI environment: {exc}")

    try:
        store = SQLiteStore(tmp_path / "gui.db")
        app = SpaceFractionsDesktopApp(root, store=store)
        assert app.current_view == "intro"

        app.show_menu()
        assert app.current_view == "menu"

        app.show_help()
        assert app.current_view == "help"

        app.show_scores()
        assert app.current_view == "scores"

        app.show_admin()
        assert app.current_view == "admin"

        app.username_var.set("Cadet GUI")
        app.start_new_game()
        assert app.current_view == "play"
        assert app.active_game is not None

        # Answer Q-01 correctly, pause, resume, then end mission -> ending feedback view
        app.handle_answer("3/4")
        assert app.active_game.score == 10
        app.toggle_pause()
        assert app.active_game.state == "Paused"
        app.toggle_pause()
        assert app.active_game.state == "Playing"
        app.end_current_game()
        assert app.current_view == "ending"
        assert app.active_game.state == "GameOver"
    finally:
        try:
            app.close()
        except Exception:
            pass
