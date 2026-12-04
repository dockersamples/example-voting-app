FROM node:22-alpine3.23@sha256:6868d4695b947ee120bffaa463fecd68cde370d7bfec92955e7c8ac576b4f475 AS node

FROM node AS dependencies
WORKDIR /deps
COPY package.json package-lock.json ./
RUN npm ci --omit=dev

FROM dependencies AS app
WORKDIR /usr/local/app
COPY server.js ./
COPY views/ ./views/

FROM app AS dev
RUN apk add --no-cache tini && \
    npm install --global nodemon@3.1.10 && \
    npm cache clean --force
# Keep dependencies available when Compose bind-mounts the source directory.
RUN mv /deps/node_modules /node_modules
ENV PORT=80
EXPOSE 80
USER 1000:1000
ENTRYPOINT ["/sbin/tini", "--"]
CMD ["nodemon", "--signal", "SIGTERM", "--inspect=0.0.0.0", "server.js"]

FROM alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2 AS final
RUN apk add --no-cache ca-certificates libstdc++ tini && \
    addgroup -g 1000 node && \
    adduser -D -u 1000 -G node -s /sbin/nologin node
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=dependencies /deps/node_modules /node_modules
WORKDIR /usr/local/app
COPY --from=app /usr/local/app/ ./
ENV PORT=80
EXPOSE 80
USER 1000:1000
ENTRYPOINT ["/sbin/tini", "--"]
CMD ["node", "server.js"]
