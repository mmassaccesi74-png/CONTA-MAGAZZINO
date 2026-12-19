@echo off
rem Avvia il programma Trasferimenti SAP (deve stare nella cartella del programma Etichette SAP)
cd /d "%~dp0"
py trasferimenti.py || python trasferimenti.py
if errorlevel 1 pause
