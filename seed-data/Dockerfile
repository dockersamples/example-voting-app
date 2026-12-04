FROM python:3.11-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

# add apache bench (ab) tool
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
    apache2-utils \
    && rm -rf /var/lib/apt/lists/* \
    && pip uninstall -y setuptools

WORKDIR /seed

COPY make-data.py generate-votes.sh ./

# create POST data files with ab friendly formats
RUN python make-data.py

USER 10001:10001
CMD ["/seed/generate-votes.sh"]
