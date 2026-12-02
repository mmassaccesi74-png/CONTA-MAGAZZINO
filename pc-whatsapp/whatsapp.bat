@echo off
rem Avvia il programma WhatsApp SAP (deve stare nella cartella del programma Etichette SAP)
cd /d "%~dp0"
py whatsapp_sap.py || python whatsapp_sap.py
if errorlevel 1 pause
