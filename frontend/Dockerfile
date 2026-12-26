# syntax=docker/dockerfile:1
# PatramIQ web image: the built app and nginx, non-root. No Node at run time.
# Bases pinned by digest. Update deliberately + rescan.
FROM node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY . .
# Shown above every page. Public, like everything in the build.
ARG VITE_NOTICE=""
RUN npm run build && node scripts/check-build.mjs

FROM nginx:stable-alpine-slim@sha256:2192246648c6f5e77d39051cc572201eca0eb006a4bad0347eeab4768415b682
# Security fixes that are newer than the base image.
RUN apk upgrade --no-cache
COPY nginx/nginx.conf nginx/security-headers.conf /etc/nginx/
COPY --from=build /src/dist /srv/app
USER 101:101
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/"]
# Not the image's entrypoint: its scripts would rewrite the configuration.
ENTRYPOINT ["nginx", "-g", "daemon off;"]
