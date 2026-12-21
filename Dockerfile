FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MPLCONFIGDIR=/tmp/matplotlib
WORKDIR /app
RUN groupadd --system library && useradd --system --gid library library \
    && install -d -m 0750 -o library -g library /data /backup
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY app.py serve.py wsgi.py ./
COPY backend ./backend
COPY frontend ./frontend
USER library
EXPOSE 8000
CMD ["python", "-m", "backend.library_app.serve"]
