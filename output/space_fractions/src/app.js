'use strict';

const path = require('node:path');
const express = require('express');
const { authenticate } = require('./auth');
const {
  createGame,
  pause,
  resume,
  gameOver,
  answerQuestion,
  submitAnswer,
  publicGameView,
} = require('./game');
const { save, load } = require('./persistence');

/**
 * Express app exposing Space Fractions browser UI (/), health check (/health),
 * and authenticated game endpoints (FR-1, NFR-1, ASR-1, ASR-2).
 */

const app = express();
app.use(express.json());
app.use(express.static(path.join(__dirname, '..', 'public')));

function loadOr404(id, res) {
  const game = load(id);
  if (!game) {
    res.status(404).json({ error: 'game_not_found', message: 'Game not found' });
    return null;
  }
  return game;
}

app.get('/health', (req, res) => {
  return res.status(200).json({ status: 'ok' });
});

app.get('/play', authenticate, (req, res) => {
  const game = createGame();
  save(game.id, game);
  return res.status(200).json({ gameId: game.id });
});

app.get('/games/:id', authenticate, (req, res) => {
  const game = loadOr404(req.params.id, res);
  if (!game) return;
  return res.status(200).json(publicGameView(game));
});

app.post('/games/:id/answer', authenticate, (req, res, next) => {
  try {
    const game = loadOr404(req.params.id, res);
    if (!game) return;

    const body = req.body && typeof req.body === 'object' ? req.body : {};
    if (typeof body.answer !== 'undefined') {
      const result = submitAnswer(game, body.answer);
      save(game.id, game);
      return res.status(200).json({
        correct: result.correct,
        expected: result.expected,
        pointsAwarded: result.pointsAwarded,
        game: publicGameView(game),
      });
    }

    if (typeof body.correct === 'boolean') {
      const points =
        typeof body.points === 'number' && Number.isFinite(body.points) && body.points >= 0
          ? body.points
          : 10;
      const result = answerQuestion(game, body.correct, points);
      save(game.id, game);
      return res.status(200).json({
        correct: result.correct,
        pointsAwarded: result.correct ? points : 0,
        game: publicGameView(game),
      });
    }

    return res.status(400).json({
      error: 'invalid_answer',
      message: 'Provide "answer" (e.g. "3/4") or boolean "correct"',
    });
  } catch (err) {
    return next(err);
  }
});

app.post('/games/:id/pause', authenticate, (req, res, next) => {
  try {
    const game = loadOr404(req.params.id, res);
    if (!game) return;
    pause(game);
    save(game.id, game);
    return res.status(200).json({ game: publicGameView(game) });
  } catch (err) {
    return next(err);
  }
});

app.post('/games/:id/resume', authenticate, (req, res, next) => {
  try {
    const game = loadOr404(req.params.id, res);
    if (!game) return;
    resume(game);
    save(game.id, game);
    return res.status(200).json({ game: publicGameView(game) });
  } catch (err) {
    return next(err);
  }
});

app.post('/games/:id/end', authenticate, (req, res, next) => {
  try {
    const game = loadOr404(req.params.id, res);
    if (!game) return;
    gameOver(game);
    save(game.id, game);
    return res.status(200).json({ game: publicGameView(game) });
  } catch (err) {
    return next(err);
  }
});

// Simple 404 for undefined routes.
app.use((req, res) => {
  return res.status(404).json({ error: 'not_found', message: 'Route not found' });
});

// Centralized error handler.
app.use((err, req, res, next) => {
  const status = err.status || 500;
  if (status >= 500) {
    console.error(err);
  }
  return res.status(status).json({
    error: err.code || 'internal_server_error',
    message: err.message || 'Internal server error',
  });
});

module.exports = app;

if (require.main === module) {
  const port = process.env.PORT || 3000;
  app.listen(port, () => {
    console.log(`Space Fractions game service listening on port ${port}`);
  });
}
