"""GameComponent: Game state machine, scoring, and SQLite-backed session recovery."""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from .persistence import SQLiteStore
from .questions import Question, default_curriculum

VALID_STATES = ("Playing", "Paused", "GameOver")
ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "Playing": ("Paused", "GameOver"),
    "Paused": ("Playing",),
    "GameOver": (),
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class InvalidTransitionError(RuntimeError):
    """Raised when attempting a state transition prohibited by StateDiagram."""


class Game:
    """UML Game entity implementing StateDiagram (Playing / Paused / GameOver) and scoring."""

    def __init__(
        self,
        *,
        store: SQLiteStore | None = None,
        username: str = "Cadet",
        questions: list[Question] | None = None,
        game_id: str | None = None,
        lives: int = 3,
    ) -> None:
        if lives < 1:
            raise ValueError("lives must be at least 1.")
        self._store = store
        self.id = game_id or str(uuid.uuid4())
        self.username = username.strip() or "Cadet"
        self.state = "Playing"
        self.score = 0
        self.lives = lives
        self.streak = 0
        self.question_index = 0
        loaded = (
            questions
            if questions is not None
            else (store.load_questions() if store is not None else default_curriculum())
        )
        if not loaded:
            raise ValueError("Game requires at least one Question.")
        self.questions: list[Question] = list(loaded)
        self.history: list[dict[str, Any]] = []
        now = _utc_now()
        self.created_at = now
        self.updated_at = now

    def play(self) -> Question | None:
        """Start or continue playing; persists initial state and returns active Question."""
        if self.state == "Paused":
            self.resume()
        elif self.state == "GameOver":
            raise InvalidTransitionError("Cannot call play() on a GameOver session.")
        self._persist()
        return self.current_question()

    def view_score(self) -> int:
        """Return current integer score (ClassDiagram viewScore)."""
        return self.score

    def viewScore(self) -> int:  # noqa: N802 - UML ClassDiagram camelCase alias
        return self.view_score()

    def current_question(self) -> Question | None:
        """Return active Question while Playing/Paused, or None when GameOver."""
        if self.state == "GameOver" or self.question_index >= len(self.questions):
            return None
        return self.questions[self.question_index]

    def transition(self, target_state: str) -> str:
        """Validate and apply a StateDiagram transition."""
        if target_state not in VALID_STATES:
            raise ValueError(f"Unknown game state: {target_state!r}")
        allowed = ALLOWED_TRANSITIONS[self.state]
        if target_state not in allowed:
            raise InvalidTransitionError(
                f"Invalid state transition from {self.state} to {target_state}."
            )
        self.state = target_state
        self.updated_at = _utc_now()
        self._persist()
        return self.state

    def pause(self) -> str:
        """Transition Playing -> Paused."""
        return self.transition("Paused")

    def resume(self) -> str:
        """Transition Paused -> Playing."""
        return self.transition("Playing")

    def game_over(self) -> str:
        """Transition Playing -> GameOver."""
        if self.state == "Paused":
            self.state = "Playing"
        return self.transition("GameOver")

    def gameOver(self) -> str:  # noqa: N802 - UML StateDiagram camelCase alias
        return self.game_over()

    def submit_answer(self, submitted: str) -> dict[str, Any]:
        """Check answer against active Question, update score/lives/state, and persist."""
        if self.state != "Playing":
            raise InvalidTransitionError(f"Cannot submit answer while game state is {self.state}.")
        question = self.current_question()
        if question is None:
            self.game_over()
            raise InvalidTransitionError("No active question remaining.")

        correct = question.check_answer(submitted)
        awarded = question.points if correct else 0
        if correct:
            self.score += awarded
            self.streak += 1
        else:
            self.streak = 0
            self.lives = max(0, self.lives - 1)

        record = {
            "question_id": question.id,
            "prompt": question.get_prompt(),
            "submitted": submitted.strip(),
            "expected": question.answer,
            "correct": correct,
            "points_awarded": awarded,
            "explanation": question.explanation,
        }
        self.history.append(record)
        self.question_index += 1
        self.updated_at = _utc_now()

        if self.lives <= 0 or self.question_index >= len(self.questions):
            self.state = "GameOver"

        self._persist()
        return {
            **record,
            "score": self.score,
            "lives": self.lives,
            "streak": self.streak,
            "state": self.state,
        }

    def accuracy_percent(self) -> int:
        """Return integer percentage of correct answers in this session."""
        if not self.history:
            return 0
        correct_count = sum(1 for item in self.history if item["correct"])
        return round((correct_count / len(self.history)) * 100)

    def _persist(self) -> None:
        if self._store is None:
            return
        self._store.save_game_record(
            {
                "id": self.id,
                "username": self.username,
                "state": self.state,
                "score": self.score,
                "lives": self.lives,
                "streak": self.streak,
                "question_index": self.question_index,
                "questions": [asdict(q) for q in self.questions],
                "history": self.history,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
            }
        )

    @classmethod
    def load(cls, store: SQLiteStore, game_id: str) -> Game | None:
        """Rehydrate a persisted Game session across application restarts (ASR-1)."""
        rec = store.load_game_record(game_id)
        if rec is None:
            return None
        questions = [Question(**q) for q in rec["questions"]]
        inst = cls(
            store=store,
            username=rec["username"],
            questions=questions,
            game_id=rec["id"],
            lives=max(1, int(rec["lives"]) or 1),
        )
        inst.state = rec["state"]
        inst.score = int(rec["score"])
        inst.lives = int(rec["lives"])
        inst.streak = int(rec["streak"])
        inst.question_index = int(rec["question_index"])
        inst.history = list(rec["history"])
        inst.created_at = rec["created_at"]
        inst.updated_at = rec["updated_at"]
        return inst
