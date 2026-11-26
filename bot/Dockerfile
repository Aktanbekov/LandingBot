FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DB_PATH=/data/leads.db

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py db.py ./

# База живёт в /data — подключите туда постоянный том
# (Railway Volume, fly volume или docker -v). Без тома заявки пропадут при пересборке.

CMD ["python", "bot.py"]
