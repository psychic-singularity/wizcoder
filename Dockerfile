FROM python:3.11-slim-trixie

RUN pip install --no-cache-dir pytest==9.1.1 \
    && useradd --create-home --uid 10001 runner
ENV HOME=/home/runner
WORKDIR /home/runner
USER runner
