FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY pacik_agent ./pacik_agent
ENV PORT=8080 AGENT_DB_PATH=/tmp/agent.db AGENT_REQUIRE_AUTH=1
USER 65532
CMD ["sh", "-c", "exec uvicorn pacik_agent.api:app --host 0.0.0.0 --port ${PORT}"]
