FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY cadastre_indexer.py .
COPY property_models.py .
COPY property_profile.py .
COPY flats.py .
COPY areas.py .
COPY area_pages.py .
COPY property_areas.py .
COPY property_area_pages.py .
COPY data ./data
COPY crm.py .
COPY notify.py .
COPY address_search.py .
COPY market.py .
COPY retention.py .
COPY data_refresh.py .
COPY index.html ./index.html
COPY ["Riga at Blue Hour_ Bridges and Spires.png", "./pacik-riga-hero.png"]
COPY pacik-riga-hero.webp ./pacik-riga-hero.webp
COPY pacik-share.jpg ./pacik-share.jpg
COPY lauris.webp ./lauris.webp
COPY privatums.html ./privatums.html
COPY consent.js ./consent.js
COPY i18n.js ./i18n.js

ENV PORT=8080
CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port ${PORT}"]
