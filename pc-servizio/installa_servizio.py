#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
installa_servizio.py - installa, riavvia o toglie il Servizio Magazzino SAP.

  python installa_servizio.py              installa (o aggiorna) e avvia
  python installa_servizio.py riavvia      ferma e riavvia (dopo aver copiato file .py nuovi)
  python installa_servizio.py togli        ferma e toglie

Il servizio e' un'operazione pianificata di Windows che parte all'accensione del server, anche senza
nessuno collegato, con il tuo utente di Windows (cosi' vede le stampanti e config.ini come i programmi).
Ogni 5 minuti Windows controlla che sia acceso e, se si e' fermato, lo riavvia.
Va eseguito come amministratore (lo fanno i file .bat).
"""

import ctypes
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from xml.sax.saxutils import escape

NOME = "Servizio Magazzino SAP"
CARTELLA = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(CARTELLA, "servizio_magazzino.py")
NECESSARI = ["servizio_magazzino.py", "sap_clabel.py", "config.ini"]
FACOLTATIVI = ["inventario.py", "etichette_rete.py", "acquisti.py", "trasferimenti.py"]
PORTE = [(8765, "Acquisti"), (8766, "Inventario ed Etichette"), (8767, "Trasferimenti")]


def amministratore():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def schtasks(*argomenti, mostra=True):
    r = subprocess.run(["schtasks", *argomenti], capture_output=not mostra, text=True)
    return r.returncode


def python_exe():
    """python.exe (non py.exe): Windows deve lanciare direttamente l'interprete."""
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        exe = os.path.join(os.path.dirname(exe), "python.exe")
    return exe


def xml_operazione(utente):
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Riceve dai telefoni (Acquisti, Conta Magazzino, Etichette, Trasferimenti) e aggiorna le anagrafiche. Cartella: {escape(CARTELLA)}</Description>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
      <Delay>PT1M</Delay>
    </BootTrigger>
    <TimeTrigger>
      <Repetition>
        <Interval>PT5M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(utente)}</UserId>
      <LogonType>Password</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(python_exe())}</Command>
      <Arguments>"{escape(SCRIPT)}"</Arguments>
      <WorkingDirectory>{escape(CARTELLA)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def porte_attive():
    out = []
    for porta, nome in PORTE:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{porta}/ping", timeout=3)
            out.append((nome, porta, True))
        except urllib.error.HTTPError:
            out.append((nome, porta, True))      # risponde (codice di accesso mancante): e' acceso
        except Exception:
            out.append((nome, porta, False))
    return out


def _chiudi(conn):
    """La connessione di sap_clabel non sempre ha close(): in quel caso si chiude quella che c'e' dentro, se c'e'."""
    for c in (conn, getattr(conn, "conn", None), getattr(conn, "_conn", None)):
        if c is not None and hasattr(c, "close"):
            try:
                c.close()
            except Exception:
                pass
            return


def prova_programmi():
    """Prima di installare: i programmi si caricano e SAP risponde?"""
    sys.path.insert(0, CARTELLA)
    os.chdir(CARTELLA)
    try:
        import sap_clabel as s
        cfg = s.carica_config()
        conn = s.connetti(cfg)
        _chiudi(conn)
        print("  Collegamento a SAP: OK")
    except (Exception, SystemExit) as e:
        print(f"  Collegamento a SAP NON riuscito: {e if not isinstance(e, SystemExit) else e.code}")
        return False
    for f in FACOLTATIVI:
        nome = f[:-3]
        try:
            __import__(nome)
            print(f"  {f}: OK")
        except ImportError:
            print(f"  {f}: non c'e' nella cartella (quella parte del servizio resta spenta)")
        except Exception as e:
            print(f"  {f}: ERRORE {e}")
            return False
    return True


def installa():
    mancano = [f for f in NECESSARI if not os.path.exists(os.path.join(CARTELLA, f))]
    if mancano:
        print("Mancano nella cartella: " + ", ".join(mancano))
        print("Copia i file del servizio nella cartella del programma Etichette SAP (dove c'e' config.ini).")
        return 1
    print("Controllo i programmi...")
    if not prova_programmi():
        print("\nCorreggi l'errore e riprova.")
        return 1

    utente = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
    print(f"\nIl servizio girera' con l'utente di Windows: {utente}")
    print("Windows ti chiede ora la PASSWORD di questo utente (non si vede mentre la scrivi).")
    print("Serve a Windows per avviare il servizio all'accensione, anche senza nessuno collegato.")
    print("Se un giorno cambi la password di Windows, rilancia installa_servizio.bat.\n")

    schtasks("/End", "/TN", NOME, mostra=False)
    with tempfile.TemporaryDirectory() as tmp:
        xml = os.path.join(tmp, "servizio.xml")
        with open(xml, "w", encoding="utf-16") as f:
            f.write(xml_operazione(utente))
        if schtasks("/Create", "/TN", NOME, "/XML", xml, "/RU", utente, "/RP", "*", "/F") != 0:
            print("\nInstallazione NON riuscita (password sbagliata?). Riprova.")
            return 1
    schtasks("/Run", "/TN", NOME)
    print("\nAttendo che il servizio parta...")
    time.sleep(8)
    stato = porte_attive()
    for nome, porta, ok in stato:
        print(f"  {nome} (porta {porta}): {'riceve' if ok else 'NON risponde'}")
    if not all(ok for _, _, ok in stato):
        print("\nSe una porta non risponde, di solito e' perche' la finestra di quel programma e' aperta e la tiene occupata:")
        print("chiudila e il servizio la prende entro 30 secondi. Il diario e' in export\\servizio_magazzino.log")
    print(f"\nFatto. Il servizio \"{NOME}\" parte da solo a ogni accensione del server.")
    return 0


def riavvia():
    schtasks("/End", "/TN", NOME)
    time.sleep(2)
    if schtasks("/Run", "/TN", NOME) != 0:
        print("Il servizio non e' installato: usa installa_servizio.bat.")
        return 1
    time.sleep(8)
    for nome, porta, ok in porte_attive():
        print(f"  {nome} (porta {porta}): {'riceve' if ok else 'NON risponde'}")
    return 0


def togli():
    schtasks("/End", "/TN", NOME)
    if schtasks("/Delete", "/TN", NOME, "/F") != 0:
        print("Il servizio non era installato.")
        return 1
    print("Servizio tolto. I programmi tornano a ricevere dai telefoni quando apri le loro finestre.")
    return 0


def main():
    if os.name != "nt":
        print("Funziona solo su Windows.")
        return 1
    if not amministratore():
        print("Serve l'amministratore: clic destro sul file .bat > Esegui come amministratore.")
        return 1
    azione = (sys.argv[1] if len(sys.argv) > 1 else "installa").lower()
    return {"installa": installa, "riavvia": riavvia, "togli": togli}.get(azione, installa)()


if __name__ == "__main__":
    codice = main()
    try:
        input("\nPremi Invio per chiudere...")
    except EOFError:
        pass
    sys.exit(codice)
