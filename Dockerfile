# 기반 이미지는 다이제스트로 고정하고, 의존성은 해시가 고정된 잠금 파일로만 설치한다 (SW 공급망 보안 가이드라인)
# 잠금 파일 갱신: python:3.12-slim 컨테이너에서 pip-compile --generate-hashes -o requirements.lock requirements.txt
FROM python:3.12-slim@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
COPY photoguard ./photoguard
COPY app ./app
COPY migrations ./migrations
RUN useradd --system --uid 10001 app && mkdir -p /data/objects && chown app /data/objects && chmod 700 /data/objects
USER app
