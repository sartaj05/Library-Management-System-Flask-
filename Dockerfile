FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MPLCONFIGDIR=/tmp/matplotlib
WORKDIR /app
RUN groupadd --system library && useradd --system --gid library library \
    && install -d -m 0750 -o library -g library /data /backup
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py serve.py wsgi.py ./
COPY library_app ./library_app
USER library
EXPOSE 8000
CMD ["python", "-m", "library_app.serve"]
