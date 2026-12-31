# Meet the Music, production image for AWS Lambda (arm64). Build:  docker build --platform linux/arm64 -t meetthemusic .
# The AWS Lambda Web Adapter lets the normal FastAPI/uvicorn app run unchanged on Lambda, and streams chat replies.
FROM python:3.12-slim

# Pinned by digest, so the adapter can't change under us. To update it: pull the new tag, read its digest, replace it here.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:0.9.1@sha256:46d6625e68cbbdd2efab4a20245977664513f13ffef47915b000d431adcea0b4 /lambda-adapter /opt/extensions/lambda-adapter

RUN apt-get update \
 && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 libgl1 \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    PORT=8080 AWS_LWA_PORT=8080 AWS_LWA_INVOKE_MODE=response_stream AWS_LWA_READINESS_CHECK_PATH=/api/health \
    MT_ENV=production

WORKDIR /app
# requirements.txt is the list we edit; requirements.lock is every package at the exact version that was tested
# (made with `pip freeze` inside the image). Update the lock when you change requirements.txt.
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock

# The meaning-search model (416 MB), before the app so that a change to the app doesn't fetch it again.
COPY scripts/fetch_search_model.py ./scripts/fetch_search_model.py
RUN python scripts/fetch_search_model.py models/bge

COPY meetthemusic ./meetthemusic
COPY web ./web
COPY kb ./kb
COPY scripts/warm_models.py ./scripts/warm_models.py
# Bake the OMR and OCR models in (Lambda's disk is read-only at run time). Settings are not needed for this step.
RUN MT_ENV=development python scripts/warm_models.py

CMD ["python", "-m", "uvicorn", "meetthemusic.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
