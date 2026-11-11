# One image, four services. Cloud Run picks the service with the SERVICE env var.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Run as an unprivileged user
RUN useradd --uid 10001 --no-create-home numbat
USER 10001

# SERVICE is one of: auth_server | bank_api | agent | web
ENV SERVICE=web
CMD ["sh", "-c", "exec uvicorn app.${SERVICE}.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
