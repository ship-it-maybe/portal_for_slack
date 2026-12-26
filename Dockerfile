FROM public.ecr.aws/docker/library/python:3.13-alpine AS builder

ENV POETRY_VERSION=2.5.3 \
    POETRY_VIRTUALENVS_IN_PROJECT=true \
    POETRY_NO_INTERACTION=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DEFAULT_TIMEOUT=300 \
    POETRY_REQUESTS_TIMEOUT=300

ARG PYPI_PROXY=""

WORKDIR /usr/src/portal-for-slack

RUN apk add --no-cache \
        gcc musl-dev linux-headers \
        postgresql-dev libffi-dev openssl-dev \
        libev-dev cargo rust \
        make

RUN HTTPS_PROXY="$PYPI_PROXY" HTTP_PROXY="$PYPI_PROXY" \
        sh -c 'pip install --upgrade pip && pip install "poetry==${POETRY_VERSION}"'

COPY pyproject.toml poetry.lock poetry.toml ./

RUN export HTTPS_PROXY="$PYPI_PROXY" HTTP_PROXY="$PYPI_PROXY"; \
    for attempt in 1 2 3; do \
        poetry install --no-root --only main && break; \
        if [ "$attempt" -eq 3 ]; then exit 1; fi; \
        sleep 15; \
    done

FROM public.ecr.aws/docker/library/python:3.13-alpine AS runtime

ENV PYTHONUNBUFFERED=1 \
    SCB_PYTHON="/usr/src/portal-for-slack/.venv/bin/python" \
    PATH="/usr/src/portal-for-slack/.venv/bin:${PATH}"

WORKDIR /usr/src/portal-for-slack

# Pick up security updates published since the base image was built.
RUN apk upgrade --no-cache \
    && apk add --no-cache postgresql-libs libev ca-certificates make

COPY --from=builder /usr/src/portal-for-slack/.venv .venv
COPY Makefile manage.py run.py LICENSE NOTICE ./
COPY core core
COPY bolt bolt

RUN /usr/local/bin/python -m pip uninstall --yes pip \
    && .venv/bin/python -m pip uninstall --yes pip \
    && mkdir -p static && make collectstatic

# Keep code and dependencies owned by root. Only the process changes identity.
RUN addgroup -g 1000 app \
    && adduser -D -u 1000 -G app app

USER app

