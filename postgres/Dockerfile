FROM postgres:15.20-alpine3.24@sha256:71280c83ff4f237f613c69f706729310e1ab65f70f6c06824bc53ba6b7480875

# The upstream entrypoint invokes gosu only to drop privileges to postgres.
RUN apk upgrade --no-cache && \
    apk add --no-cache su-exec && \
    ln -sf "$(PATH=/usr/sbin:/usr/bin:/sbin:/bin command -v su-exec)" /usr/local/bin/gosu && \
    test "$(gosu postgres id -un)" = postgres
