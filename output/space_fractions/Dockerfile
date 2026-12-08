FROM node:20-alpine

WORKDIR /app

# Install production dependencies deterministically from lockfile.
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund

# Copy application source and static assets.
COPY src ./src
COPY public ./public
COPY openapi.yaml ./openapi.yaml
COPY internal.proto ./internal.proto
COPY sql ./sql
COPY k8s ./k8s

# Persistent game-state directory (file-based store, ASR-1) writable by non-root node user.
ENV GAME_STORE_DIR=/data
ENV PORT=3000

RUN mkdir -p /data && chown -R node:node /data /app

EXPOSE 3000

USER node

CMD ["node", "src/app.js"]
