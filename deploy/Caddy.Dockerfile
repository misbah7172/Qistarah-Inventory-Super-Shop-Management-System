FROM node:24-alpine AS frontend-builder

WORKDIR /frontend
ENV CI=true
RUN corepack enable && corepack prepare pnpm@11.1.3 --activate

COPY frontend/package.json frontend/pnpm-lock.yaml* frontend/pnpm-workspace.yaml* ./
RUN pnpm install --frozen-lockfile || pnpm install

COPY frontend/ ./
RUN pnpm build

FROM caddy:2-alpine

COPY --from=frontend-builder /frontend/dist /srv/frontend
COPY deploy/Caddyfile /etc/caddy/Caddyfile

EXPOSE 80 443
