-- DDL for persisted Space Fractions curriculum questions and admin credentials (ASR-1, ASR-2).
-- Note: Architecture_Documentation.md lines 35 and 307 reference sql/question_ddl.sql
-- without providing it inline (MISSING_REFERENCED_FILE); this schema closes that gap (DEC-2).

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

CREATE TABLE IF NOT EXISTS admins (
    username TEXT PRIMARY KEY,
    salt_hex TEXT NOT NULL,
    password_hash_hex TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
