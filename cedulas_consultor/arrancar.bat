@echo off
echo ===================================
echo  Sistema de Consulta de Cedulas
echo ===================================
echo.

REM Sincronizar cambios de WSL a Windows
echo [1/2] Sincronizando archivos...
wsl -d Ubuntu -- bash -c "cp -r ~/cositas/elecciones/cedulas_consultor/app /mnt/c/cedulas_app/ && cp ~/cositas/elecciones/cedulas_consultor/run.py /mnt/c/cedulas_app/ && cp ~/cositas/elecciones/cedulas_consultor/data/captured_headers.json /mnt/c/cedulas_app/data/ 2>/dev/null; echo OK"

REM Arrancar servidor desde Windows (IP colombiana — requerida por la API)
echo [2/2] Arrancando servidor desde Windows...
echo.
echo Abre tu navegador en: http://localhost:8000
echo Para detener: Ctrl+C
echo.
cd /d C:\cedulas_app
C:\Python314\python.exe run.py

pause
