@echo off
chcp 65001 >nul
echo ============================================
echo   Neon Code - Virtual Office Server
echo ============================================
echo.

echo [1/2] Запуск FastAPI-сервера на порту 8000...
start "VoiceServer" cmd /k "cd /d %~dp0 && uvicorn voice_server:app --host 0.0.0.0 --port 8000"

timeout /t 2 /nobreak >nul

echo [2/2] Запуск ngrok (проброс порта 8000 наружу)...
echo.
echo  После запуска ngrok скопируйте URL вида:
echo    https://xxxx-xx-xx-xxx-xxx.ngrok-free.app
echo.
echo  Вставьте его в Vapi Dashboard:
echo    Phone Numbers - ваш номер - Server URL:
echo      https://xxxx.ngrok-free.app/inbound
echo.
echo    Settings - General - Server URL:
echo      https://xxxx.ngrok-free.app/webhook/vapi
echo.
echo ============================================
echo.

ngrok http 8000

pause
