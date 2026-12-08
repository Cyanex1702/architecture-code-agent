'use strict';

/**
 * OAuth2-stub bearer-token authentication middleware.
 *
 * This is a local MVP stub for ASR-2 (security). It enforces the bearer-token
 * shape expected by the documented OAuth2 requirement without running a full
 * OAuth2 provider. Penetration testing and vulnerability scanning are deferred
 * to CI/production (see DEC-3).
 *
 * Valid stub token: "stub-token-123" (sent as Authorization: Bearer stub-token-123)
 */

const STUB_TOKEN = 'stub-token-123';

/**
 * Extract the bearer token from the Authorization header.
 * @param {string} header
 * @returns {string|null} the token, or null if missing/malformed
 */
function extractBearerToken(header) {
  if (typeof header !== 'string') return null;
  const parts = header.trim().split(/\s+/);
  if (parts.length !== 2) return null;
  if (parts[0].toLowerCase() !== 'bearer') return null;
  if (!parts[1]) return null;
  return parts[1];
}

/**
 * Auth middleware: req.user is set on success; 401 on missing/invalid token.
 * @param {import('express').Request} req
 * @param {import('express').Response} res
 * @param {import('express').NextFunction} next
 */
function authenticate(req, res, next) {
  const authHeader = req.headers.authorization;
  const token = extractBearerToken(authHeader);

  if (token === null) {
    return res.status(401).json({ error: 'unauthorized', message: 'Missing bearer token' });
  }

  if (token !== STUB_TOKEN) {
    return res.status(401).json({ error: 'unauthorized', message: 'Invalid bearer token' });
  }

  req.user = { sub: 'stub-user', token };
  next();
}

module.exports = { authenticate, STUB_TOKEN, extractBearerToken };
