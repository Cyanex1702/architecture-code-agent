'use strict';

const { v4: uuidv4 } = require('uuid');

/**
 * Game state machine and scoring logic (FR-1, NFR-1).
 *
 * States: Playing -> Paused -> Playing -> GameOver
 * Transitions (from OBS-002 / D-004 StateDiagram):
 *   [*] -> Playing
 *   Playing -> Paused
 *   Paused -> Playing
 *   Playing -> GameOver
 */

const VALID_STATES = ['Playing', 'Paused', 'GameOver'];

const ALLOWED_TRANSITIONS = {
  Playing: ['Paused', 'GameOver'],
  Paused: ['Playing'],
  GameOver: [],
};

const DENOMINATORS_EASY = [2, 3, 4, 5, 6];
const DENOMINATORS_ALL = [2, 3, 4, 5, 6, 8, 10, 12];
const OPS_EASY = ['+', '-', '×'];
const OPS_ALL = ['+', '-', '×', '÷'];

function randInt(min, max) {
  return Math.floor(Math.random() * (max - min + 1)) + min;
}

function pickRandom(items) {
  return items[randInt(0, items.length - 1)];
}

/**
 * Compute greatest common divisor using non-negative integers.
 * @param {number} a
 * @param {number} b
 * @returns {number}
 */
function gcd(a, b) {
  let x = Math.abs(Math.trunc(a));
  let y = Math.abs(Math.trunc(b));
  while (y !== 0) {
    const t = y;
    y = x % y;
    x = t;
  }
  return x || 1;
}

/**
 * Simplify numerator/denominator with sign normalized onto numerator.
 * @param {number} numerator
 * @param {number} denominator
 * @returns {{ numerator: number, denominator: number }}
 */
function simplifyFraction(numerator, denominator) {
  if (!Number.isInteger(numerator) || !Number.isInteger(denominator) || denominator === 0) {
    throw new Error('Fraction requires integer numerator and non-zero integer denominator');
  }
  if (numerator === 0) {
    return { numerator: 0, denominator: 1 };
  }
  const sign = denominator < 0 ? -1 : 1;
  const num = numerator * sign;
  const den = Math.abs(denominator);
  const divisor = gcd(num, den);
  return { numerator: num / divisor, denominator: den / divisor };
}

/**
 * Format a simplified fraction as string ("k" when denominator === 1, else "n/d").
 * @param {{ numerator: number, denominator: number }} frac
 * @returns {string}
 */
function formatFraction(frac) {
  const simplified = simplifyFraction(frac.numerator, frac.denominator);
  if (simplified.denominator === 1) {
    return String(simplified.numerator);
  }
  return `${simplified.numerator}/${simplified.denominator}`;
}

/**
 * Parse a fraction from string ("a/b" or "k") or object ({ numerator, denominator }).
 * Returns simplified { numerator, denominator } or null if invalid / zero denominator.
 * @param {string|{ numerator: number, denominator: number }} input
 * @returns {{ numerator: number, denominator: number }|null}
 */
function parseFraction(input) {
  if (input && typeof input === 'object' && !Array.isArray(input)) {
    const n = Number(input.numerator);
    const d = Number(input.denominator);
    if (!Number.isInteger(n) || !Number.isInteger(d) || d === 0) return null;
    return simplifyFraction(n, d);
  }
  if (typeof input === 'number' && Number.isInteger(input)) {
    return simplifyFraction(input, 1);
  }
  if (typeof input !== 'string') return null;
  const trimmed = input.trim();
  if (!trimmed) return null;
  const intMatch = /^(-?\d+)$/.exec(trimmed);
  if (intMatch) {
    return simplifyFraction(Number.parseInt(intMatch[1], 10), 1);
  }
  const fracMatch = /^(-?\d+)\s*\/\s*(\d+)$/.exec(trimmed);
  if (!fracMatch) return null;
  const num = Number.parseInt(fracMatch[1], 10);
  const den = Number.parseInt(fracMatch[2], 10);
  if (!Number.isInteger(num) || !Number.isInteger(den) || den <= 0) return null;
  return simplifyFraction(num, den);
}

/**
 * Generate a 6th-grade fraction arithmetic question.
 * @param {number} [level=1]
 */
function generateQuestion(level = 1) {
  const denPool = level <= 2 ? DENOMINATORS_EASY : DENOMINATORS_ALL;
  const op = pickRandom(level <= 1 ? OPS_EASY : OPS_ALL);
  let d1 = pickRandom(denPool);
  let d2 = pickRandom(denPool);
  let n1 = randInt(1, d1 - 1);
  let n2 = randInt(1, d2 - 1);

  let rawNum;
  let rawDen;
  if (op === '+') {
    rawNum = n1 * d2 + n2 * d1;
    rawDen = d1 * d2;
  } else if (op === '-') {
    if (n1 * d2 < n2 * d1) {
      [n1, n2] = [n2, n1];
      [d1, d2] = [d2, d1];
    }
    rawNum = n1 * d2 - n2 * d1;
    rawDen = d1 * d2;
  } else if (op === '×') {
    rawNum = n1 * n2;
    rawDen = d1 * d2;
  } else {
    rawNum = n1 * d2;
    rawDen = d1 * n2;
  }

  const expected = simplifyFraction(rawNum, rawDen);
  const opNames = { '+': 'add', '-': 'subtract', '×': 'multiply', '÷': 'divide' };
  return {
    id: uuidv4(),
    prompt: `${n1}/${d1} ${op} ${n2}/${d2}`,
    type: opNames[op],
    expected,
    expectedText: formatFraction(expected),
    points: 10,
  };
}

/**
 * Create a new game in the Playing state.
 * @returns {Object}
 */
function createGame() {
  const now = new Date().toISOString();
  return {
    id: uuidv4(),
    state: 'Playing',
    score: 0,
    lives: 3,
    streak: 0,
    questionsAnswered: 0,
    currentQuestion: generateQuestion(1),
    history: [],
    createdAt: now,
    updatedAt: now,
  };
}

/**
 * Validate that a state is one of the allowed states.
 * @param {string} state
 * @returns {boolean}
 */
function isValidState(state) {
  return VALID_STATES.includes(state);
}

/**
 * Check whether a transition from fromState to toState is allowed.
 * @param {string} fromState
 * @param {string} toState
 * @returns {boolean}
 */
function canTransition(fromState, toState) {
  if (!isValidState(fromState) || !isValidState(toState)) return false;
  return ALLOWED_TRANSITIONS[fromState].includes(toState);
}

/**
 * Transition a game to a new state, validating the transition.
 * @param {Object} game
 * @param {string} toState
 * @returns {Object} the updated game
 */
function transition(game, toState) {
  if (!game) throw new Error('game is required');
  if (!isValidState(toState)) {
    const err = new Error(`Invalid state: ${toState}`);
    err.status = 400;
    err.code = 'invalid_state';
    throw err;
  }
  if (!canTransition(game.state, toState)) {
    const err = new Error(`Invalid transition from ${game.state} to ${toState}`);
    err.status = 409;
    err.code = 'invalid_state';
    throw err;
  }
  game.state = toState;
  if (toState === 'GameOver') {
    game.currentQuestion = null;
  }
  game.updatedAt = new Date().toISOString();
  return game;
}

/**
 * Pause a Playing game.
 * @param {Object} game
 * @returns {Object}
 */
function pause(game) {
  return transition(game, 'Paused');
}

/**
 * Resume a Paused game.
 * @param {Object} game
 * @returns {Object}
 */
function resume(game) {
  return transition(game, 'Playing');
}

/**
 * End a Playing game (GameOver).
 * @param {Object} game
 * @returns {Object}
 */
function gameOver(game) {
  return transition(game, 'GameOver');
}

/**
 * Add points to a game's score. Only allowed while Playing.
 * @param {Object} game
 * @param {number} points
 * @returns {Object}
 */
function addScore(game, points) {
  if (!game) throw new Error('game is required');
  if (typeof points !== 'number' || !Number.isFinite(points) || points < 0) {
    throw new Error('points must be a non-negative finite number');
  }
  if (game.state !== 'Playing') {
    throw new Error('Cannot add score: game is not Playing');
  }
  game.score += points;
  game.updatedAt = new Date().toISOString();
  return game;
}

/**
 * Answer a question: add points on correct answer, transition to GameOver on
 * incorrect answer. A minimal scoring rule used by NFR-1 responsiveness tests.
 * @param {Object} game
 * @param {boolean} correct
 * @param {number} points
 * @returns {{ game: Object, correct: boolean }}
 */
function answerQuestion(game, correct, points = 10) {
  if (!game) throw new Error('game is required');
  if (typeof correct !== 'boolean') throw new Error('correct must be a boolean');
  if (game.state !== 'Playing') {
    const err = new Error('Cannot answer: game is not Playing');
    err.status = 409;
    err.code = 'invalid_state';
    throw err;
  }
  if (correct) {
    addScore(game, points);
    return { game, correct: true };
  }
  gameOver(game);
  return { game, correct: false };
}

/**
 * Grade a fraction answer string or object against the active question.
 * Accepts equivalent fractions (e.g. "2/4" for "1/2").
 * @param {Object} game
 * @param {string|{ numerator: number, denominator: number }} answerInput
 * @returns {{ correct: boolean, expected: string, pointsAwarded: number, game: Object }}
 */
function submitAnswer(game, answerInput) {
  if (!game) throw new Error('game is required');
  if (game.state !== 'Playing') {
    const err = new Error('Cannot answer: game is not Playing');
    err.status = 409;
    err.code = 'invalid_state';
    throw err;
  }
  if (!game.currentQuestion) {
    game.currentQuestion = generateQuestion((game.questionsAnswered || 0) + 1);
  }
  const parsed = parseFraction(answerInput);
  if (!parsed) {
    const err = new Error('Answer must be a fraction like "3/4" or whole number');
    err.status = 400;
    err.code = 'invalid_answer';
    throw err;
  }

  const q = game.currentQuestion;
  const isCorrect =
    parsed.numerator === q.expected.numerator && parsed.denominator === q.expected.denominator;
  const submittedText =
    typeof answerInput === 'object' && answerInput !== null
      ? `${answerInput.numerator}/${answerInput.denominator}`
      : String(answerInput).trim();

  if (!Array.isArray(game.history)) {
    game.history = [];
  }
  game.questionsAnswered = (game.questionsAnswered || 0) + 1;

  if (isCorrect) {
    addScore(game, q.points);
    game.streak = (game.streak || 0) + 1;
    game.history.push({
      prompt: q.prompt,
      submitted: submittedText,
      expected: q.expectedText,
      correct: true,
      pointsAwarded: q.points,
    });
    if (game.history.length > 50) {
      game.history = game.history.slice(-50);
    }
    game.currentQuestion = generateQuestion(game.questionsAnswered + 1);
    return { correct: true, expected: q.expectedText, pointsAwarded: q.points, game };
  }

  game.streak = 0;
  game.lives = Math.max(0, (typeof game.lives === 'number' ? game.lives : 1) - 1);
  game.history.push({
    prompt: q.prompt,
    submitted: submittedText,
    expected: q.expectedText,
    correct: false,
    pointsAwarded: 0,
  });
  if (game.history.length > 50) {
    game.history = game.history.slice(-50);
  }
  if (game.lives <= 0) {
    gameOver(game);
  } else {
    game.currentQuestion = generateQuestion(game.questionsAnswered + 1);
    game.updatedAt = new Date().toISOString();
  }
  return { correct: false, expected: q.expectedText, pointsAwarded: 0, game };
}

/**
 * Strip server-side answer keys before returning game state over HTTP.
 * @param {Object} game
 * @returns {Object}
 */
function publicGameView(game) {
  return {
    id: game.id,
    state: game.state,
    score: game.score,
    lives: typeof game.lives === 'number' ? game.lives : 3,
    streak: typeof game.streak === 'number' ? game.streak : 0,
    questionsAnswered: typeof game.questionsAnswered === 'number' ? game.questionsAnswered : 0,
    currentQuestion: game.currentQuestion
      ? {
          id: game.currentQuestion.id,
          prompt: game.currentQuestion.prompt,
          type: game.currentQuestion.type,
          points: game.currentQuestion.points,
        }
      : null,
    history: Array.isArray(game.history) ? game.history : [],
    createdAt: game.createdAt,
    updatedAt: game.updatedAt,
  };
}

module.exports = {
  createGame,
  isValidState,
  canTransition,
  transition,
  pause,
  resume,
  gameOver,
  addScore,
  answerQuestion,
  submitAnswer,
  publicGameView,
  gcd,
  simplifyFraction,
  formatFraction,
  parseFraction,
  generateQuestion,
  VALID_STATES,
  ALLOWED_TRANSITIONS,
};
