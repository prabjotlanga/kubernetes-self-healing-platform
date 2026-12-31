FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY healer/ healer/
USER 10001:10001
CMD ["python", "-m", "healer.controller"]
