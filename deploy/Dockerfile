# Toronto Help Directory: the website only (portal/serve.py, standard library Python).
# The data pipeline (collect.py, normalize.py, build_jobs.py) keeps running on the PC; it copies the finished
# database to /mnt/user/appdata/city-resources/data, which is mounted at /app/data.
FROM python:3.12-slim

# opening hours are worked out in Toronto time; the slim image has no time zone files of its own
RUN pip install --no-cache-dir tzdata==2025.2

WORKDIR /app
COPY portal/ /app/portal/
COPY submissions.py review_submissions.py /app/

ENV PYTHONUNBUFFERED=1 \
    PORTAL_HOST=0.0.0.0 \
    PORTAL_TRUST_PROXY=1 \
    TZ=America/Toronto

RUN useradd --uid 99 --gid 100 --no-create-home --shell /usr/sbin/nologin portal 2>/dev/null || true
USER 99:100

EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=10s --start-period=120s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/topics', timeout=8)" || exit 1

CMD ["python", "-I", "portal/serve.py", "8765"]
