'use strict';

const assert = require('node:assert');
const { test, describe, after } = require('node:test');
const supertest = require('supertest');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const tmpStoreDir = fs.mkdtempSync(path.join(os.tmpdir(), 'spacefractions-test-'));
process.env.GAME_STORE_DIR = tmpStoreDir;

after(() => {
  fs.rmSync(tmpStoreDir, { recursive: true, force: true });
});

const app = require('../src/app');
const {
  createGame,
  pause,
  resume,
  gameOver,
  addScore,
  answerQuestion,
  canTransition,
  transition,
  parseFraction,
  generateQuestion,
} = require('../src/game');
const { save, load, remove, readStore, getStoreFile } = require('../src/persistence');

const STUB_TOKEN = 'stub-token-123';

describe('T-FR-1: GET /play', () => {
  test('returns 200 with { gameId } when authenticated', async () => {
    const res = await supertest(app)
      .get('/play')
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(200);
    assert.ok(res.body.gameId);
    assert.match(res.body.gameId, /^[0-9a-f-]{36}$/);
    remove(res.body.gameId);
  });

  test('returns 401 when no bearer token is provided', async () => {
    const res = await supertest(app).get('/play').expect(401);
    assert.equal(res.body.error, 'unauthorized');
    assert.ok(res.body.message);
  });

  test('returns 401 when an invalid bearer token is provided', async () => {
    const res = await supertest(app)
      .get('/play')
      .set('Authorization', 'Bearer wrong-token')
      .expect(401);
    assert.equal(res.body.error, 'unauthorized');
  });

  test('returns 404 for an undefined route', async () => {
    await supertest(app).get('/nonexistent').expect(404);
  });

  test('persists the created game to disk', async () => {
    const res = await supertest(app)
      .get('/play')
      .set('Authorization', `Bearer ${STUB_TOKEN}`);
    const loaded = load(res.body.gameId);
    assert.ok(loaded);
    assert.equal(loaded.state, 'Playing');
    remove(res.body.gameId);
  });
});

describe('T-ASR-2: auth stub middleware', () => {
  test('rejects missing Authorization header (401)', async () => {
    const res = await supertest(app).get('/play').expect(401);
    assert.equal(res.body.error, 'unauthorized');
    assert.match(res.body.message, /Missing bearer token/);
  });

  test('rejects malformed Authorization header (401)', async () => {
    const res = await supertest(app)
      .get('/play')
      .set('Authorization', 'Token abc')
      .expect(401);
    assert.equal(res.body.error, 'unauthorized');
  });

  test('accepts valid stub bearer token (200)', async () => {
    const res = await supertest(app)
      .get('/play')
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(200);
    assert.ok(res.body.gameId);
    remove(res.body.gameId);
  });

  test('rejects invalid stub bearer token (401)', async () => {
    const res = await supertest(app)
      .get('/play')
      .set('Authorization', 'Bearer invalid-token')
      .expect(401);
    assert.equal(res.body.error, 'unauthorized');
  });
});

describe('T-NFR-1: game state machine transitions and scoring', () => {
  test('Playing -> Paused -> Playing -> GameOver transitions are valid', () => {
    const game = createGame();
    assert.equal(game.state, 'Playing');

    const paused = pause(game);
    assert.equal(paused.state, 'Paused');

    const resumed = resume(paused);
    assert.equal(resumed.state, 'Playing');

    const over = gameOver(resumed);
    assert.equal(over.state, 'GameOver');
  });

  test('GameOver cannot transition to any other state', () => {
    assert.equal(canTransition('GameOver', 'Playing'), false);
    assert.equal(canTransition('GameOver', 'Paused'), false);
  });

  test('addScore works while Playing and throws when not Playing', () => {
    const game = createGame();
    addScore(game, 10);
    assert.equal(game.score, 10);

    const paused = createGame();
    pause(paused);
    assert.throws(() => addScore(paused, 5));
  });

  test('answerQuestion adds score on correct and ends game on incorrect', () => {
    const correctGame = createGame();
    const r1 = answerQuestion(correctGame, true, 10);
    assert.equal(r1.correct, true);
    assert.equal(correctGame.score, 10);
    assert.equal(correctGame.state, 'Playing');

    const wrongGame = createGame();
    const r2 = answerQuestion(wrongGame, false, 10);
    assert.equal(r2.correct, false);
    assert.equal(wrongGame.state, 'GameOver');
  });

  test('createGame produces unique ids', () => {
    const ids = new Set([createGame().id, createGame().id, createGame().id]);
    assert.equal(ids.size, 3);
  });
});

describe('T-ASR-1: persistence durability', () => {
  test('save then load returns the same state', () => {
    const game = createGame();
    save(game.id, game);
    const loaded = load(game.id);
    assert.equal(loaded.state, game.state);
    assert.equal(loaded.score, game.score);
    remove(game.id);
  });

  test('load returns null for unknown gameId', () => {
    assert.equal(load('00000000-0000-0000-0000-000000000000'), null);
  });

  test('save+load simulates restart durability', () => {
    const game = createGame();
    save(game.id, game);

    const store = readStore();
    assert.ok(Object.prototype.hasOwnProperty.call(store, game.id));
    assert.equal(store[game.id].state, 'Playing');

    remove(game.id);
  });

  test('corrupt persistence file throws', () => {
    const storeFile = getStoreFile();
    const backup = fs.existsSync(storeFile) ? fs.readFileSync(storeFile, 'utf8') : null;
    try {
      fs.writeFileSync(storeFile, '{ not valid json', 'utf8');
      assert.throws(() => readStore(), /Corrupt persistence file/);
    } finally {
      if (backup === null) {
        try { fs.rmSync(storeFile); } catch {}
      } else {
        fs.writeFileSync(storeFile, backup, 'utf8');
      }
    }
  });
});

describe('T-FR-1 / T-NFR-1: web UI, REST gameplay endpoints, and fraction math', () => {
  test('GET / serves the Space Fractions browser UI (200 text/html)', async () => {
    const res = await supertest(app).get('/').expect(200);
    assert.match(res.headers['content-type'], /text\/html/);
    assert.match(res.text, /Space Fractions/);
    assert.match(res.text, /Start Mission/);
  });

  test('GET /health returns 200 { status: "ok" } without auth', async () => {
    const res = await supertest(app).get('/health').expect(200);
    assert.deepEqual(res.body, { status: 'ok' });
  });

  test('GET /games/:id omits expected answer key and enforces auth and 404', async () => {
    await supertest(app).get('/games/00000000-0000-0000-0000-000000000000').expect(401);
    await supertest(app)
      .get('/games/00000000-0000-0000-0000-000000000000')
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(404);

    const started = await supertest(app)
      .get('/play')
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(200);
    const view = await supertest(app)
      .get(`/games/${started.body.gameId}`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(200);

    assert.equal(view.body.id, started.body.gameId);
    assert.equal(view.body.state, 'Playing');
    assert.equal(view.body.lives, 3);
    assert.ok(view.body.currentQuestion);
    assert.ok(view.body.currentQuestion.prompt);
    assert.equal(view.body.currentQuestion.expected, undefined);
    assert.equal(view.body.currentQuestion.expectedText, undefined);
    remove(started.body.gameId);
  });

  test('POST /games/:id/answer accepts equivalent fractions, rejects malformed inputs, and handles 3 wrong answers -> GameOver', async () => {
    const started = await supertest(app)
      .get('/play')
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(200);
    const id = started.body.gameId;

    const stored = load(id);
    const eqAnswer = `${stored.currentQuestion.expected.numerator * 2}/${stored.currentQuestion.expected.denominator * 2}`;

    const okRes = await supertest(app)
      .post(`/games/${id}/answer`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .send({ answer: eqAnswer })
      .expect(200);
    assert.equal(okRes.body.correct, true);
    assert.equal(okRes.body.pointsAwarded, 10);
    assert.equal(okRes.body.game.score, 10);
    assert.equal(okRes.body.game.streak, 1);

    for (const bad of ['abc', '1/0', '']) {
      await supertest(app)
        .post(`/games/${id}/answer`)
        .set('Authorization', `Bearer ${STUB_TOKEN}`)
        .send({ answer: bad })
        .expect(400);
    }

    const boolRes = await supertest(app)
      .post(`/games/${id}/answer`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .send({ correct: true, points: 5 })
      .expect(200);
    assert.equal(boolRes.body.correct, true);
    assert.equal(boolRes.body.game.score, 15);

    for (let i = 0; i < 3; i += 1) {
      const wrongRes = await supertest(app)
        .post(`/games/${id}/answer`)
        .set('Authorization', `Bearer ${STUB_TOKEN}`)
        .send({ answer: '999/1' })
        .expect(200);
      assert.equal(wrongRes.body.correct, false);
      assert.equal(wrongRes.body.game.lives, 2 - i);
      if (i === 2) {
        assert.equal(wrongRes.body.game.state, 'GameOver');
      }
    }

    await supertest(app)
      .post(`/games/${id}/answer`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .send({ answer: '1/2' })
      .expect(409);

    remove(id);
  });

  test('POST /games/:id/pause, /resume, /end enforce state machine and return 409 on invalid transitions', async () => {
    const started = await supertest(app)
      .get('/play')
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(200);
    const id = started.body.gameId;

    const p1 = await supertest(app)
      .post(`/games/${id}/pause`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(200);
    assert.equal(p1.body.game.state, 'Paused');

    // Pause twice -> 409; answer while paused -> 409
    await supertest(app)
      .post(`/games/${id}/pause`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(409);
    await supertest(app)
      .post(`/games/${id}/answer`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .send({ answer: '1/2' })
      .expect(409);

    const r1 = await supertest(app)
      .post(`/games/${id}/resume`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(200);
    assert.equal(r1.body.game.state, 'Playing');

    const e1 = await supertest(app)
      .post(`/games/${id}/end`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(200);
    assert.equal(e1.body.game.state, 'GameOver');

    // Resume after GameOver -> 409
    await supertest(app)
      .post(`/games/${id}/resume`)
      .set('Authorization', `Bearer ${STUB_TOKEN}`)
      .expect(409);

    remove(id);
  });

  test('parseFraction and generateQuestion produce valid simplified results', () => {
    assert.deepEqual(parseFraction(' 6 / 8 '), { numerator: 3, denominator: 4 });
    assert.deepEqual(parseFraction('2'), { numerator: 2, denominator: 1 });
    assert.deepEqual(parseFraction({ numerator: 4, denominator: 6 }), { numerator: 2, denominator: 3 });
    assert.equal(parseFraction('1/0'), null);
    assert.equal(parseFraction('not-a-fraction'), null);

    const seenOps = new Set();
    for (let i = 0; i < 60; i += 1) {
      const q = generateQuestion(4);
      seenOps.add(q.type);
      assert.ok(q.expected.denominator >= 1);
      assert.ok(q.expected.numerator >= 0);
      assert.equal(parseFraction(q.expectedText).numerator, q.expected.numerator);
    }
    assert.ok(seenOps.has('add'));
    assert.ok(seenOps.has('subtract'));
    assert.ok(seenOps.has('multiply'));
    assert.ok(seenOps.has('divide'));
  });
});

describe('error paths', () => {
  test('transition throws on invalid state', () => {
    const game = createGame();
    assert.throws(() => transition(game, 'NotAState'));
  });

  test('transition throws on disallowed transition', () => {
    const game = createGame();
    assert.throws(() => resume(game));
  });

  test('createGame id is a valid UUID', () => {
    const game = createGame();
    assert.match(game.id, /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
  });
});
