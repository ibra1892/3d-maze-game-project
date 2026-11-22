@echo off
cd /d "%~dp0"
echo Gerekli paketler kontrol ediliyor...
python -m pip install -q -r requirements.txt
if errorlevel 1 (
  echo Paketler kurulamadi. Internet baglantisini kontrol edin.
  pause
  exit /b 1
)
python app.py
pause
