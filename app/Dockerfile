# The service and the load generator, in one image. PYTHON_IMAGE is the pinned base image from versions.env; `make up`
# passes it (scripts/up.sh), and so does CI.
ARG PYTHON_IMAGE

FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt /tmp/requirements.txt
# --require-hashes: every package, direct or not, must match a hash in requirements.txt.
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: -r /tmp/requirements.txt

FROM ${PYTHON_IMAGE}
COPY --from=build /opt/venv /opt/venv
COPY slo_demo /app/slo_demo
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "slo_demo.app:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--timeout-graceful-shutdown", "10"]
