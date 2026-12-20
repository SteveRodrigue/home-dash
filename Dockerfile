FROM python:3.13-alpine

LABEL org.opencontainers.image.source="https://github.com/SteveRodrigue/home-dash" \
      org.opencontainers.image.description="One landing page for every app on the Unraid server"

ENV PYTHONUNBUFFERED=1 PORT=8080 DATA_DIR=/config
WORKDIR /app
COPY home_dash.py .

EXPOSE 8080
VOLUME /config
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"

# Runs as root because reading /var/run/docker.sock needs it on Unraid.
# The socket is mounted read-only and the app only lists containers.
CMD ["python", "home_dash.py"]
