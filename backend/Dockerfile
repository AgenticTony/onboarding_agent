# Production image for the backend service.
#
# This file is a contract, pinned by backend/tests/test_wo02.py:
#   - base image python:3.12-slim
#   - installs only the production lock (requirements.lock)
#   - ends with a non-root USER
#   - carries no development tool
FROM python:3.12-slim

# Never write byte-code inside the image, and never buffer the JSON logs.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# The service user, created before any code or dependency is laid down.
RUN addgroup --system portal \
    && adduser --system --ingroup portal portal

# Dependencies first, in their own cacheable layer, from the production
# lock only: the image never installs pytest, ruff or any other dev tool.
COPY requirements.lock ./requirements.lock
RUN pip install --no-cache-dir -r requirements.lock

# The application code.
COPY app ./app

USER portal

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]