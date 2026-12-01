#!/usr/bin/env bash
# macOS / Linux: ./baslat.sh
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
python manage.py migrate -v0
python manage.py ornek_subeleri_kur
python manage.py shell -c "from django.contrib.auth.models import User; import sys; sys.exit(0 if User.objects.filter(is_staff=True).exists() else 1)" || python manage.py yonetici_olustur
echo "Tarayıcıda açın: http://localhost:8001/giris/"
python manage.py runserver 0.0.0.0:8001
