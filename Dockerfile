FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ASK_SQL_ENVIRONMENT=production \
    ASK_SQL_DATA_DIR=/data

RUN useradd --create-home --uid 10001 app
WORKDIR /app

COPY pyproject.toml constraints.txt README.md ./
COPY src ./src
RUN pip install --no-cache-dir -c constraints.txt .

# The synthetic sample database. A named volume mounted on /data starts with this content.
COPY sample_data ./sample_data
RUN mkdir /data && python -m sample_data.generate && chown -R app:app /data

USER app
VOLUME /data
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD ["python", "-c", \
    "import urllib.request as r; r.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4)"]
CMD ["ask-sql", "--host", "0.0.0.0", "--port", "8501"]
