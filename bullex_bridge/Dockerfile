FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
# Upstream's wheel omits http/ because it has no __init__.py. Repair the
# package before building its wheel, and pin the exact audited source.
RUN git clone https://github.com/CassDs/bullexapi.git /tmp/bullex-source \
    && cd /tmp/bullex-source \
    && git checkout 3178f332db662ea60c570c842362b391aa618c57 \
    && touch bullexapi/http/__init__.py \
    && pip install --no-cache-dir --no-deps . \
    && cd /app && rm -rf /tmp/bullex-source \
    && python -c "from bullexapi.stable_api import Bullex; from bullexapi.http.login import Login; import websocket; assert websocket.__version__ == '1.8.0'"
COPY bridge.py transport.py coordinator.py serve.py ./
RUN python -c "import bridge, coordinator; assert bridge.app and coordinator.app"
CMD ["python", "serve.py"]
