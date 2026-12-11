# Filamentvoorraad - één image voor Docker én de Home Assistant-app.
# Updates kunnen daarna via de app (Instellingen > Systeem > upload filamentvoorraad-x.y.z.tar.gz).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_ROOT_USER_ACTION=ignore \
    DATA_DIR=/data FV_BASE=/opt/fv/base PORT=8000

COPY backend/requirements.txt /opt/fv/requirements.txt
RUN pip install --no-cache-dir -r /opt/fv/requirements.txt

COPY VERSION /opt/fv/base/VERSION
COPY backend /opt/fv/base/backend
COPY frontend /opt/fv/base/frontend
COPY packaging/container/run.py /opt/fv/run.py

VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"

CMD ["python", "/opt/fv/run.py"]
