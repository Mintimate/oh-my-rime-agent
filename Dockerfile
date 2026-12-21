FROM node:24-bookworm-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY tsconfig.json vite.config.ts index.html favicon.svg ./
COPY src ./src
COPY server ./server
COPY agents ./agents
COPY scripts ./scripts
RUN npm run build:all && npm run test:offline && npm prune --omit=dev --no-audit --no-fund

FROM node:24-bookworm-slim
WORKDIR /app
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.version=$VERSION org.opencontainers.image.revision=$REVISION
ENV NODE_ENV=production HOST=0.0.0.0 PORT=9001 SESSION_DB=/data/agent.sqlite APP_VERSION=$VERSION
COPY --from=build /app/node_modules ./node_modules
COPY --from=build /app/build ./build
COPY --from=build /app/dist ./dist
RUN mkdir /data && chown 10001:10001 /data
USER 10001:10001
EXPOSE 9001
HEALTHCHECK --interval=30s --timeout=4s --start-period=8s --retries=3 CMD ["node","-e","fetch('http://127.0.0.1:9001/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]
CMD ["node","--env-file-if-exists=/run/secrets/agent.env","build/index.mjs"]
