FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1

COPY . .

RUN pip install --no-cache-dir .[web]

EXPOSE 8430

VOLUME ["/root/.config/selfgaming"]

CMD ["python", "-m", "selfgaming.web"]
