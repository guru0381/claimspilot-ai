FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
COPY data ./data
COPY ui ./ui
COPY reports ./reports
RUN pip install --no-cache-dir -e ".[openai]"
ENV CLAIMSPILOT_DB_PATH=/tmp/claimspilot.db
EXPOSE 8000
CMD ["claimspilot", "serve", "--host", "0.0.0.0", "--port", "8000"]
