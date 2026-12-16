FROM python:3.11-slim

WORKDIR /app

# Set environment variables to keep builds predictable and logs focused
ENV PIP_DEFAULT_TIMEOUT=1000 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    PYTHONUNBUFFERED=1

# Install runtime libraries needed by ML/vector wheels
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Upgrade pip, setuptools, and wheel first to ensure smooth installs
RUN pip install --no-cache-dir --upgrade pip setuptools wheel

# Copy requirements
COPY requirements.txt .

# Install dependencies with verbose output and longer timeout
RUN pip install --timeout 1000 --retries 3 -r requirements.txt

# Copy backend only
COPY backend backend/

# Create necessary directories (will be empty on first run)
RUN mkdir -p uploads db

# Expose port
EXPOSE 8000

# Set environment variables
ENV FLASK_ENV=production
ENV FLASK_DEBUG=false
ENV PORT=8000

# Run application with single worker + threads so the in-memory FAISS index is shared
CMD exec gunicorn --workers 1 --threads 4 --worker-class gthread --timeout 120 --bind 0.0.0.0:$PORT backend.app:app
