FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    LEDGER_DB_PATH=/data/family_ledger.db \
    FLASK_DEBUG=0

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata fonts-wqy-zenhei gosu \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --user-group --create-home ledger \
    && mkdir -p /data \
    && chown ledger:ledger /data

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt gunicorn==23.0.0

COPY app.py family.py ledger_files.py ledger_logs.py ledger_reports.py ./
COPY templates/ templates/
COPY static/ static/

EXPOSE 5050

ENTRYPOINT ["sh", "-ec", "if [ \"$(id -u)\" = 0 ]; then chown ledger:ledger /data; for file in /data/family_ledger.db /data/family_ledger.db-wal /data/family_ledger.db-shm /data/family_ledger.db-journal; do if [ -f \"$file\" ]; then chown ledger:ledger \"$file\"; fi; done; exec gosu ledger \"$@\"; fi; exec \"$@\"", "--"]
CMD ["sh", "-c", "python -c 'from app import init_db; init_db()' && exec gunicorn --bind 0.0.0.0:5050 --workers 1 --threads 4 --timeout 120 app:app"]
