FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
# 2026-12-30 (Trivy, DevOps review): the base image's setuptools 78.1.0 (CVE-2025-47273; its vendored jaraco.context
# 5.3.0, CVE-2026-23949) and wheel 0.45.1 (CVE-2026-24049) upgraded first; setuptools 84 vendors jaraco.context 6.1.0.
RUN pip install --no-cache-dir --upgrade pip "setuptools>=84" "wheel>=0.46.2" \
 && pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 3000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "3000"]
