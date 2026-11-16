FROM python:3.12-slim

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# RapidOCR downloads its models on first use; fetch them at build time so the server never has to
RUN python -c "from rapidocr import RapidOCR; RapidOCR()"
COPY app ./app
COPY extension ./extension

ENV DATA_DIR=/srv/data
VOLUME ["/srv/data"]
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
