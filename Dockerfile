FROM python:3.12-alpine

LABEL description="JAMF Dashboard - Device monitoring dashboard for JAMF Pro"
LABEL version="3.0.0"

# Install dependencies for Pillow (image generation) and git
RUN apk add --no-cache \
    jpeg-dev \
    zlib-dev \
    freetype-dev \
    libpng-dev \
    ttf-dejavu \
    git

# Create app directory
WORKDIR /app

# Clone the latest code from GitHub
ARG REPO_URL=https://github.com/Dejmacro/jamfdash.git
ARG BRANCH=main
RUN git clone --depth 1 --branch ${BRANCH} ${REPO_URL} . \
    && pip install --no-cache-dir -r requirements.txt

# Create data directory for SQLite database and device config
RUN mkdir -p /data

# Expose HTTP port
EXPOSE 8080

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD wget --no-verbose --tries=1 --spider http://127.0.0.1:8080/jamfdash.html || exit 1

# Run the application
CMD ["python", "app.py"]
