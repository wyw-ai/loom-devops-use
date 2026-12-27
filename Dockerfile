ARG PYTHON_IMAGE=python:3.14-slim-bookworm
FROM ${PYTHON_IMAGE}
WORKDIR /opt/loom
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# github-use signs via the system CLI. Keep pre-provisioned images buildable offline.
RUN if ! command -v openssl >/dev/null; then apt-get update && \
      apt-get install -y --no-install-recommends openssl && rm -rf /var/lib/apt/lists/*; fi
ARG DEVOPS_BUNDLE_WIREGUARD=0
RUN if [ "$DEVOPS_BUNDLE_WIREGUARD" = 1 ]; then \
      apt-get update && \
      apt-get install -y --no-install-recommends iproute2 wireguard-tools util-linux && \
      rm -rf /var/lib/apt/lists/*; fi
COPY requirements.txt ./
COPY host/wheels/ /opt/wheels/
RUN if ls /opt/wheels/*.whl >/dev/null 2>&1; then \
      python -m pip install --no-cache-dir --no-index --find-links=/opt/wheels -r requirements.txt; \
    else python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt; fi
COPY . .
# Private checkouts may be 0700/0600. Keep sources root-owned and readable by the runtime group.
RUN chgrp -R 10001 /opt/loom && chmod -R g+rX /opt/loom
ARG DEVOPS_BUNDLE_FRPC
ARG DEVOPS_FRPC_SHA256
RUN if [ "$DEVOPS_BUNDLE_FRPC" = 1 ]; then python -I -B host/install_frpc.py; fi
RUN python -I -B -c "import sys;sys.path.insert(0,'.');from release import build;build('dist')"
USER 10001:10001
ENTRYPOINT ["python","-I","-B","/opt/loom/host/main.py"]
CMD ["serve"]
