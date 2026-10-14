FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ops_agent ./ops_agent
COPY tests ./tests
COPY pyproject.toml .

EXPOSE 8004
CMD ["uvicorn", "ops_agent.api:app", "--host", "0.0.0.0", "--port", "8004"]
