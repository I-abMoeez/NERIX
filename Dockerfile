FROM node:24-alpine AS frontend
WORKDIR /app
COPY Frontend/package*.json ./
RUN npm ci
COPY Frontend/index.html Frontend/vite.config.js Frontend/postcss.config.js Frontend/tailwind.config.js ./
COPY Frontend/src ./src
RUN npm run build

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY --from=frontend /app/dist ./dist
ENV NERIX_STORAGE=/data
VOLUME ["/data"]
EXPOSE 8000
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
