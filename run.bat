@echo off
cd /d %~dp0
call .\venv\Scripts\activate
echo Starting HU CS & IT Knowledge Engine on Flask...
echo Open your browser at: http://localhost:5000
python app.py
pause
