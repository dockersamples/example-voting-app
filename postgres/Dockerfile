FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS pgdg-key
RUN set -eux; apt-get -o Acquire::Retries=3 -o Acquire::https::Timeout=20 update; apt-get install -y --no-install-recommends gnupg; rm -rf /var/lib/apt/lists/*
COPY ACCC4CF8.asc /tmp/ACCC4CF8.asc
RUN set -eux; \
    echo '0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76  /tmp/ACCC4CF8.asc' | sha256sum -c -; \
    actual="$(gpg --batch --show-keys --with-colons /tmp/ACCC4CF8.asc | awk -F: '$1 == "fpr" {print $10; exit}')"; \
    test "$actual" = 'B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8'; \
    mkdir -p /out; gpg --batch --import /tmp/ACCC4CF8.asc; gpg --batch --export "$actual" > /out/postgres.gpg

FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
RUN set -eux; \
    groupadd -r postgres --gid=999; \
    useradd -r -g postgres --uid=999 --home-dir=/var/lib/postgresql --shell=/bin/bash postgres; \
    install -d -o postgres -g postgres -m 1777 /var/lib/postgresql; \
    install -d -o postgres -g postgres -m 3777 /run/postgresql; \
    mkdir -p /usr/local/lib/tmpfiles.d; \
    printf '%s\n' 'd /var/lib/postgresql 1777 postgres postgres' 'd /run/postgresql 3777 postgres postgres' > /usr/local/lib/tmpfiles.d/postgresql-common.conf
RUN set -eux; \
    apt-get -o Acquire::Retries=3 -o Acquire::https::Timeout=20 update; \
    apt-get install -y --no-install-recommends locales; \
    if [ -f /etc/dpkg/dpkg.cfg.d/docker ]; then sed -ri '/\/usr\/share\/locale/d' /etc/dpkg/dpkg.cfg.d/docker; fi; \
    echo 'en_US.UTF-8 UTF-8' >> /etc/locale.gen; locale-gen; \
    locale -a | grep -i '^en_US\.utf8$'; \
    mkdir -p /usr/local/share/keyrings /docker-entrypoint-initdb.d; \
    rm -rf /var/lib/apt/lists/*
ENV LANG=en_US.utf8
COPY --from=pgdg-key /out/postgres.gpg /usr/local/share/keyrings/postgres.gpg
ENV PG_MAJOR=15
ENV PATH="$PATH:/usr/lib/postgresql/15/bin"
ENV PG_VERSION=15.20-1.pgdg24.04+1
RUN set -eux; \
    printf '%s\n' 'Acquire::Retries "3"; Acquire::https::Timeout "20"; Acquire::http::Timeout "20";' > /etc/apt/apt.conf.d/80network-retries; \
    echo 'deb [signed-by=/usr/local/share/keyrings/postgres.gpg] http://apt.postgresql.org/pub/repos/apt noble-pgdg main 15' > /etc/apt/sources.list.d/pgdg.list; \
    apt-get update; apt-get install -y --no-install-recommends postgresql-common; \
    sed -ri 's/#(create_main_cluster) .*$/\1 = false/' /etc/postgresql-common/createcluster.conf; \
    apt-get install -y --no-install-recommends "postgresql-15=$PG_VERSION"; \
    rm -f /etc/ssl/private/ssl-cert-snakeoil.key; \
    rm -rf /var/lib/apt/lists/*; command -v setpriv; postgres --version
RUN set -eux; \
    dpkg-divert --add --rename --divert /usr/share/postgresql/postgresql.conf.sample.dpkg /usr/share/postgresql/15/postgresql.conf.sample; \
    cp /usr/share/postgresql/postgresql.conf.sample.dpkg /usr/share/postgresql/postgresql.conf.sample; \
    sed -ri "s!^#?(listen_addresses)\\s*=\\s*\\S+.*!\\1 = '*'!" /usr/share/postgresql/postgresql.conf.sample; \
    grep -F "listen_addresses = '*'" /usr/share/postgresql/postgresql.conf.sample; \
    ln -s ../postgresql.conf.sample /usr/share/postgresql/15/postgresql.conf.sample
ENV PGDATA=/var/lib/postgresql/data
RUN install -d -o postgres -g postgres -m 1777 "$PGDATA"
VOLUME /var/lib/postgresql/data
COPY docker-entrypoint.sh docker-ensure-initdb.sh /usr/local/bin/
RUN ln -sT docker-ensure-initdb.sh /usr/local/bin/docker-enforce-initdb.sh
USER 999:999
ENTRYPOINT ["docker-entrypoint.sh"]
STOPSIGNAL SIGINT
EXPOSE 5432
CMD ["postgres"]
