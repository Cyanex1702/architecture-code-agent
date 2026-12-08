'use strict';

const crypto = require('node:crypto');
const fs = require('fs');
const path = require('path');

/**
 * Durable JSON file store for game state (ASR-1).
 *
 * Persists game state to a JSON file on disk so that state survives a
 * simulated restart. PostgreSQL 14-15 is the documented production target and
 * is deferred offline (see DEC-2); this file store is the local substitute.
 */

function getStoreDir() {
  return process.env.GAME_STORE_DIR || path.join(__dirname, '..', 'data');
}

function getStoreFile() {
  return process.env.GAME_STORE_FILE || path.join(getStoreDir(), 'games.json');
}

/**
 * Ensure the storage directory exists.
 */
function ensureDir() {
  const dir = path.dirname(getStoreFile());
  if (!fs.existsSync(dir)) {
    fs.mkdirSync(dir, { recursive: true });
  }
}

/**
 * Read the entire store from disk. Returns an empty object if the file is
 * missing or empty. Throws a descriptive error if the file is corrupt (not
 * valid JSON).
 * @returns {Record<string, any>}
 */
function readStore() {
  const storeFile = getStoreFile();
  ensureDir();
  if (!fs.existsSync(storeFile)) {
    return {};
  }
  const raw = fs.readFileSync(storeFile, 'utf8');
  if (!raw || !raw.trim()) {
    return {};
  }
  try {
    return JSON.parse(raw);
  } catch (err) {
    const corruptError = new Error(
      `Corrupt persistence file: ${storeFile} (${err.message})`
    );
    corruptError.code = 'CORRUPT_STORE';
    throw corruptError;
  }
}

/**
 * Write the entire store to disk atomically (write to unique temp, then rename).
 * @param {Record<string, any>} store
 */
function writeStore(store) {
  const storeFile = getStoreFile();
  ensureDir();
  const tmpFile = `${storeFile}.${process.pid}.${crypto.randomBytes(6).toString('hex')}.tmp`;
  fs.writeFileSync(tmpFile, JSON.stringify(store, null, 2), 'utf8');
  try {
    fs.renameSync(tmpFile, storeFile);
  } catch (err) {
    try {
      fs.rmSync(tmpFile, { force: true });
    } catch {
      // ignore cleanup error
    }
    throw err;
  }
}

/**
 * Save a game's state under its gameId.
 * @param {string} gameId
 * @param {any} state
 */
function save(gameId, state) {
  if (!gameId) throw new Error('gameId is required');
  const store = readStore();
  store[gameId] = state;
  writeStore(store);
}

/**
 * Load a game's state by gameId. Returns null if not found.
 * @param {string} gameId
 * @returns {any|null}
 */
function load(gameId) {
  if (!gameId) throw new Error('gameId is required');
  const store = readStore();
  return Object.prototype.hasOwnProperty.call(store, gameId) ? store[gameId] : null;
}

/**
 * Remove a game's state by gameId.
 * @param {string} gameId
 */
function remove(gameId) {
  if (!gameId) throw new Error('gameId is required');
  const store = readStore();
  if (Object.prototype.hasOwnProperty.call(store, gameId)) {
    delete store[gameId];
    writeStore(store);
  }
}

/**
 * List all gameIds currently persisted.
 * @returns {string[]}
 */
function list() {
  const store = readStore();
  return Object.keys(store);
}

const exported = { save, load, remove, list, readStore, writeStore, getStoreDir, getStoreFile };
Object.defineProperty(exported, 'STORE_FILE', {
  enumerable: true,
  get: getStoreFile,
});

module.exports = exported;
