FROM node:24-alpine AS dependencies

WORKDIR /workspace
RUN npm install --global pnpm@11.0.0
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY frontend/package.json frontend/package.json
COPY admin-frontend/package.json admin-frontend/package.json
RUN pnpm install --frozen-lockfile

FROM dependencies AS frontend-source
COPY frontend ./frontend

FROM frontend-source AS web-build
RUN pnpm --dir frontend build

FROM frontend-source AS admin-build
COPY admin-frontend ./admin-frontend
RUN pnpm --dir admin-frontend build

FROM nginx:1.29-alpine AS runtime
COPY infra/docker/frontend/proxy.conf /etc/nginx/proxy-astrofi.conf
EXPOSE 80

FROM runtime AS admin-web
COPY infra/docker/frontend/admin-nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=admin-build /workspace/admin-frontend/dist /usr/share/nginx/html

FROM runtime AS web
COPY infra/docker/frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=web-build /workspace/frontend/dist /usr/share/nginx/html
