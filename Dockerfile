FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY photoguard ./photoguard
COPY app ./app
COPY migrations ./migrations
RUN useradd --system --uid 10001 app && mkdir -p /data/objects && chown app /data/objects && chmod 700 /data/objects
USER app
