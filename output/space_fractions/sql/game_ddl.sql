-- DDL for the games table (artifact A-003, ASR-1).
--
-- This file substitutes for the missing sql/question_ddl.sql
-- (referenced_only at documentation lines 35 and 307).
-- PostgreSQL 14-15 is the documented production target; this DDL is the
-- local/substitute schema. The file-based store (src/persistence.js) is used
-- for the local MVP, with a migration path to PostgreSQL documented in DEC-2.

CREATE TABLE IF NOT EXISTS games (
    game_id UUID PRIMARY KEY,
    state VARCHAR(20) NOT NULL DEFAULT 'Playing',
    score INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_games_state ON games(state);
CREATE INDEX IF NOT EXISTS idx_games_updated_at ON games(updated_at);
