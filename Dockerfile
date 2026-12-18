FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MPLCONFIGDIR=/tmp/matplotlib
WORKDIR /app
RUN groupadd --system library && useradd --system --gid library library \
    && install -d -m 0750 -o library -g library /data /backup
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY static ./static
COPY templates ./templates
USER library
EXPOSE 8000
CMD ["python", "serve.py"]
