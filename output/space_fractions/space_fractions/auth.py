"""UserComponent & AdminComponent: actor models and PBKDF2 credential guard (ASR-2)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from .game import Game
from .persistence import SQLiteStore
from .questions import Question


@dataclass(slots=True)
class User:
    """UML User actor/class (UseCaseDiagram / ClassDiagram)."""

    username: str
    id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def __post_init__(self) -> None:
        self.username = self.username.strip()
        if not self.username:
            raise ValueError("Username must be non-empty.")

    def play_game(self, game: Game) -> Question | None:
        """Start or resume a Game session for this user."""
        game.username = self.username
        return game.play()

    def playGame(self, game: Game) -> Question | None:  # noqa: N802 - UML ClassDiagram alias
        return self.play_game(game)

    def view_score(self, game: Game) -> int:
        """Inspect score of a Game session."""
        return game.view_score()

    def viewScore(self, game: Game) -> int:  # noqa: N802 - UML ClassDiagram alias
        return self.view_score(game)


class Admin:
    """UML Admin actor/class enforcing credential authentication before question updates."""

    def __init__(
        self,
        username: str,
        store: SQLiteStore,
        *,
        admin_id: str | None = None,
    ) -> None:
        cleaned = username.strip()
        if not cleaned:
            raise ValueError("Admin username must be non-empty.")
        self.id = admin_id or str(uuid.uuid4())
        self.username = cleaned
        self._store = store
        self._authenticated = False

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated

    def authenticate(self, password: str) -> bool:
        """Authenticate against salted PBKDF2-HMAC-SHA256 admin store (ASR-2)."""
        self._authenticated = self._store.verify_admin(self.username, password)
        return self._authenticated

    def logout(self) -> None:
        self._authenticated = False

    def update_questions(self, questions: list[Question]) -> None:
        """Replace question bank in SQLite; raises PermissionError if unauthenticated."""
        if not self._authenticated:
            raise PermissionError("Admin authentication required to update questions (ASR-2).")
        self._store.replace_questions(questions)

    def updateQuestions(self, questions: list[Question]) -> None:  # noqa: N802 - UML alias
        self.update_questions(questions)
