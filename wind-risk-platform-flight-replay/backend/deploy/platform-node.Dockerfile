FROM jupyter/scipy-notebook:latest
USER root
RUN /opt/conda/bin/python -m venv /opt/platform
ENV PATH="/opt/platform/bin:${PATH}" PYTHONUNBUFFERED=1 TZ=Asia/Shanghai
COPY requirements.txt /tmp/platform-requirements.txt
RUN pip install --disable-pip-version-check --no-cache-dir -r /tmp/platform-requirements.txt
ENTRYPOINT []
