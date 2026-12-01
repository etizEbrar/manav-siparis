@echo off
REM Windows: baslat.bat dosyasına çift tıklayın
cd /d "%~dp0"
if not exist .venv py -3 -m venv .venv
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
python manage.py migrate -v0
python manage.py ornek_subeleri_kur
python manage.py shell -c "from django.contrib.auth.models import User; import sys; sys.exit(0 if User.objects.filter(is_staff=True).exists() else 1)" || python manage.py yonetici_olustur
echo Tarayicida acin: http://localhost:8001/giris/
python manage.py runserver 0.0.0.0:8001
pause
