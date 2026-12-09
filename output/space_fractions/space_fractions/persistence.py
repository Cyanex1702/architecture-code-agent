"""ASR-1 Durable SQLite storage for Space Fractions desktop game sessions and questions."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .questions import Question, default_curriculum

PBKDF2_ITERATIONS = 120_000
DEFAULT_ADMIN_USER = "admin"
DEFAULT_ADMIN_PASSWORD = "admin-space-2026"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    """Return (salt_hex, pbkdf2_sha256_hex) for secure credential storage (ASR-2)."""
    raw_salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), raw_salt, PBKDF2_ITERATIONS)
    return raw_salt.hex(), digest.hex()


def verify_password(password: str, salt_hex: str, expected_hex: str) -> bool:
    """Constant-time verification of a PBKDF2-HMAC-SHA256 password digest."""
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    _, candidate_hex = hash_password(password, salt=salt)
    return secrets.compare_digest(candidate_hex, expected_hex)


class CorruptDatabaseError(RuntimeError):
    """Raised when the underlying SQLite file is corrupt or unreadable."""


class SQLiteStore:
    """Durable local SQLite repository backing GameComponent, QuestionComponent, and Admin."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        if db_path is not None:
            self.db_path = Path(db_path)
        else:
            env_path = os.environ.get("SPACE_FRACTIONS_DB", "").strip()
            if env_path:
                self.db_path = Path(env_path)
            else:
                base = Path(__file__).resolve().parent.parent / "data"
                self.db_path = base / "space_fractions.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            return conn
        except sqlite3.DatabaseError as exc:
            raise CorruptDatabaseError(
                f"SQLite store {self.db_path} is corrupt or unreadable: {exc}"
            ) from exc

    def _initialize(self) -> None:
        try:
            with self._connect() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS questions (
                        id TEXT PRIMARY KEY,
                        sort_order INTEGER NOT NULL,
                        prompt TEXT NOT NULL,
                        answer TEXT NOT NULL,
                        options_json TEXT NOT NULL,
                        explanation TEXT NOT NULL DEFAULT '',
                        topic TEXT NOT NULL DEFAULT 'Fractions',
                        points INTEGER NOT NULL DEFAULT 10,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS games (
                        id TEXT PRIMARY KEY,
                        username TEXT NOT NULL,
                        state TEXT NOT NULL,
                        score INTEGER NOT NULL,
                        lives INTEGER NOT NULL,
                        streak INTEGER NOT NULL,
                        question_index INTEGER NOT NULL,
                        questions_json TEXT NOT NULL,
                        history_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS admins (
                        username TEXT PRIMARY KEY,
                        salt_hex TEXT NOT NULL,
                        password_hash_hex TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                cur = conn.execute("SELECT COUNT(*) AS cnt FROM questions;")
                if int(cur.fetchone()["cnt"]) == 0:
                    self._write_questions_tx(conn, default_curriculum())

                cur_adm = conn.execute("SELECT COUNT(*) AS cnt FROM admins;")
                if int(cur_adm.fetchone()["cnt"]) == 0:
                    init_pw = (
                        os.environ.get("SPACE_FRACTIONS_ADMIN_PASSWORD", "").strip()
                        or DEFAULT_ADMIN_PASSWORD
                    )
                    salt_hex, digest_hex = hash_password(init_pw)
                    conn.execute(
                        """
                        INSERT INTO admins (username, salt_hex, password_hash_hex, updated_at)
                        VALUES (?, ?, ?, ?);
                        """,
                        (DEFAULT_ADMIN_USER, salt_hex, digest_hex, _utc_now()),
                    )
        except sqlite3.DatabaseError as exc:
            raise CorruptDatabaseError(
                f"Failed to initialize SQLite store {self.db_path}: {exc}"
            ) from exc

    def _write_questions_tx(self, conn: sqlite3.Connection, questions: list[Question]) -> None:
        if not questions:
            raise ValueError("Question bank cannot be empty.")
        now = _utc_now()
        conn.execute("DELETE FROM questions;")
        for idx, q in enumerate(questions):
            conn.execute(
                """
                INSERT INTO questions (
                    id, sort_order, prompt, answer, options_json,
                    explanation, topic, points, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    q.id,
                    idx,
                    q.prompt,
                    q.answer,
                    json.dumps(q.options),
                    q.explanation,
                    q.topic,
                    q.points,
                    now,
                ),
            )

    def load_questions(self) -> list[Question]:
        """Load ordered curriculum questions from SQLite."""
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM questions ORDER BY sort_order ASC, id ASC;"
                ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise CorruptDatabaseError(f"Failed reading questions: {exc}") from exc

        return [
            Question(
                id=str(r["id"]),
                prompt=str(r["prompt"]),
                answer=str(r["answer"]),
                options=list(json.loads(str(r["options_json"]))),
                explanation=str(r["explanation"]),
                topic=str(r["topic"]),
                points=int(r["points"]),
            )
            for r in rows
        ]

    def replace_questions(self, questions: list[Question]) -> None:
        """Atomically replace question bank inside a single SQLite transaction."""
        if not questions:
            raise ValueError("At least one question is required.")
        with self._connect() as conn:
            self._write_questions_tx(conn, questions)

    def verify_admin(self, username: str, password: str) -> bool:
        """Verify admin credentials using salted PBKDF2-HMAC-SHA256."""
        if not username or not password:
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT salt_hex, password_hash_hex FROM admins WHERE username = ?;",
                (username.strip(),),
            ).fetchone()
        if row is None:
            return False
        return verify_password(password, str(row["salt_hex"]), str(row["password_hash_hex"]))

    def save_game_record(self, payload: dict[str, Any]) -> None:
        """Upsert a game session snapshot atomically."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO games (
                    id, username, state, score, lives, streak,
                    question_index, questions_json, history_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    username = excluded.username,
                    state = excluded.state,
                    score = excluded.score,
                    lives = excluded.lives,
                    streak = excluded.streak,
                    question_index = excluded.question_index,
                    questions_json = excluded.questions_json,
                    history_json = excluded.history_json,
                    updated_at = excluded.updated_at;
                """,
                (
                    payload["id"],
                    payload["username"],
                    payload["state"],
                    int(payload["score"]),
                    int(payload["lives"]),
                    int(payload["streak"]),
                    int(payload["question_index"]),
                    json.dumps(payload["questions"]),
                    json.dumps(payload["history"]),
                    payload["created_at"],
                    payload["updated_at"],
                ),
            )

    def load_game_record(self, game_id: str) -> dict[str, Any] | None:
        """Load a persisted game snapshot by ID, or None if absent."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM games WHERE id = ?;", (game_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": str(row["id"]),
            "username": str(row["username"]),
            "state": str(row["state"]),
            "score": int(row["score"]),
            "lives": int(row["lives"]),
            "streak": int(row["streak"]),
            "question_index": int(row["question_index"]),
            "questions": json.loads(str(row["questions_json"])),
            "history": json.loads(str(row["history_json"])),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def list_top_scores(self, limit: int = 15) -> list[dict[str, Any]]:
        """Return top recorded missions ordered by score descending."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, username, state, score, streak, updated_at
                FROM games
                ORDER BY score DESC, updated_at DESC
                LIMIT ?;
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]
