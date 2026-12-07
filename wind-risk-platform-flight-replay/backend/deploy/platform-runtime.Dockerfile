FROM wind-platform-api:py311-v1
COPY cpython.tar.gz /tmp/wind-cpython.tar.gz
RUN mkdir -p /opt/wind-cpython \
    && tar -xzf /tmp/wind-cpython.tar.gz --strip-components=1 -C /opt/wind-cpython \
    && rm /tmp/wind-cpython.tar.gz \
    && ln -sfn /opt/wind-cpython/bin/python3.11 /opt/platform/bin/python \
    && /opt/wind-cpython/bin/python3.11 -m venv --without-pip --upgrade /opt/platform \
    && /opt/platform/bin/python -c "import ssl, sqlite3, sys, numpy, cfgrib, eccodes, uvicorn; assert sys.version_info[:3] == (3, 11, 18); assert sys.base_prefix == '/opt/wind-cpython'"
