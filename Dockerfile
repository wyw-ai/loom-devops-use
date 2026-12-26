ARG PYTHON_IMAGE=python:3.14-slim-bookworm
FROM ${PYTHON_IMAGE}
WORKDIR /opt/loom
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt ./
COPY host/wheels/ /opt/wheels/
RUN if ls /opt/wheels/*.whl >/dev/null 2>&1; then \
      python -m pip install --no-cache-dir --no-index --find-links=/opt/wheels -r requirements.txt; \
    else python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt; fi
COPY . .
RUN python -I -B -c "import sys;sys.path.insert(0,'.');from release import build;build('dist')"
USER 10001:10001
ENTRYPOINT ["python","-I","-B","/opt/loom/host/main.py"]
CMD ["serve"]
