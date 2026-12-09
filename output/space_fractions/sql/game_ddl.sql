-- DDL for persisted Space Fractions game sessions (Artifact A-003, ASR-1).
-- Local desktop application uses SQLite WAL (space_fractions/persistence.py);
-- this SQL schema documents the relational table contract and PostgreSQL migration target.

CREATE TABLE IF NOT EXISTS games (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('Playing', 'Paused', 'GameOver')),
    score INTEGER NOT NULL DEFAULT 0,
    lives INTEGER NOT NULL DEFAULT 3,
    streak INTEGER NOT NULL DEFAULT 0,
    question_index INTEGER NOT NULL DEFAULT 0,
    questions_json TEXT NOT NULL,
    history_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_games_score ON games(score DESC, updated_at DESC);
