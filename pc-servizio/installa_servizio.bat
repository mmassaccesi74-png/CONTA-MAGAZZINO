@echo off
rem Installa e avvia il Servizio Magazzino SAP. Clic destro > Esegui come amministratore.
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (py installa_servizio.py ) else (python installa_servizio.py )
