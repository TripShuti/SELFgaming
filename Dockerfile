FROM python:3.12-slim

WORKDIR /app

COPY . .

RUN pip install --no-cache-dir .[web]

EXPOSE 8420

VOLUME ["/root/.config/selfgaming"]

CMD ["python", "-m", "selfgaming.web"]
