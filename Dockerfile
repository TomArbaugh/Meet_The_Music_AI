# Meet the Music, production image for AWS Lambda (arm64). Build:  docker build --platform linux/arm64 -t meetthemusic .
# The AWS Lambda Web Adapter lets the normal FastAPI/uvicorn app run unchanged on Lambda, and streams chat replies.
FROM python:3.12-slim

COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:0.9.1 /lambda-adapter /opt/extensions/lambda-adapter

RUN apt-get update \
 && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 libgl1 \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    PORT=8080 AWS_LWA_PORT=8080 AWS_LWA_INVOKE_MODE=response_stream AWS_LWA_READINESS_CHECK_PATH=/api/health \
    MT_ENV=production

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY meetthemusic ./meetthemusic
COPY web ./web
COPY kb ./kb
COPY scripts/warm_models.py ./scripts/warm_models.py
# Bake the OMR and OCR models in (Lambda's disk is read-only at run time). Settings are not needed for this step.
RUN MT_ENV=development python scripts/warm_models.py

CMD ["python", "-m", "uvicorn", "meetthemusic.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
