FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY manage.py .
COPY family_finance family_finance
COPY ledger ledger
COPY scripts scripts
RUN DJANGO_DEBUG=1 python manage.py collectstatic --noinput

EXPOSE 8000
CMD ["gunicorn", "family_finance.wsgi:application", "--bind", "0.0.0.0:8000"]
