@echo off
cd /d %~dp0
if not exist .venv (
  python -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt
if not exist .env (
  copy .env.example .env
  echo.
  echo Edit .env with your BOT_TOKEN and referral link, then run this again.
  echo.
  pause
  exit /b
)
python make_sample.py
python bot.py
pause
