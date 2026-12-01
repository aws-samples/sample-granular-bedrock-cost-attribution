# product_qa_agent for EKS Fargate (linux/amd64). Serves FastAPI on :8080.
FROM --platform=linux/amd64 public.ecr.aws/docker/library/python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py .

EXPOSE 8080
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8080"]
