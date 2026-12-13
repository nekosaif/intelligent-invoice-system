# PostgreSQL 18 + pgvector + pg_textsearch. Versions verified in docs/stack-verification.md.
# trixie (Debian 13): bookworm's libsqlite3 and zlib1g carry unfixed CRITICAL CVEs (docs/security.md).
ARG PG_IMAGE=postgres:18.7-trixie@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328

FROM ${PG_IMAGE} AS build
ARG PGVECTOR_VERSION=1.0.0
ARG PGVECTOR_SHA256=4c51677b5620bce4544f06b34e354805ce05662be58927ae6119ce54c4d15952
ARG PG_TEXTSEARCH_VERSION=1.6.1
ARG PG_TEXTSEARCH_SHA256=ab8d12cf67ae5b838deed415b2e3a1fd2fae8e627d2ef4dcdf43d6be3f5445b3
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential ca-certificates curl postgresql-server-dev-18 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
# Release tarballs are checked against SHA-256 pins before unpacking.
# OPTFLAGS="" builds portable code (no -march=native), so the image runs on any x86-64 host.
RUN curl -fsSL -o pgvector.tar.gz https://github.com/pgvector/pgvector/archive/refs/tags/v${PGVECTOR_VERSION}.tar.gz \
 && echo "${PGVECTOR_SHA256}  pgvector.tar.gz" | sha256sum -c - \
 && tar -xzf pgvector.tar.gz \
 && make -C pgvector-${PGVECTOR_VERSION} OPTFLAGS="" \
 && make -C pgvector-${PGVECTOR_VERSION} OPTFLAGS="" install DESTDIR=/out
RUN curl -fsSL -o pg_textsearch.tar.gz https://github.com/timescale/pg_textsearch/archive/refs/tags/v${PG_TEXTSEARCH_VERSION}.tar.gz \
 && echo "${PG_TEXTSEARCH_SHA256}  pg_textsearch.tar.gz" | sha256sum -c - \
 && tar -xzf pg_textsearch.tar.gz \
 && make -C pg_textsearch-${PG_TEXTSEARCH_VERSION} \
 && make -C pg_textsearch-${PG_TEXTSEARCH_VERSION} install DESTDIR=/out

FROM ${PG_IMAGE}
COPY --from=build /out/usr/ /usr/
COPY init.sql /docker-entrypoint-initdb.d/10-init.sql
# gosu only drops root, and this image never runs as root; its Go runtime carries CVE-2025-68121.
RUN rm /usr/local/bin/gosu
USER postgres
CMD ["postgres", "-c", "shared_preload_libraries=pg_textsearch"]
