#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
servizio_magazzino.py - Servizio Magazzino SAP

Riceve dai telefoni al posto delle finestre, sempre acceso anche senza nessuno collegato al server:

  porta 8765  app Acquisti Magazzino      (documenti in export/ricevuti)
  porta 8766  app Conta Magazzino         (conteggi in conteggi_ricevuti)
              app Etichette SAP           (passa le richieste alla finestra Etichette SAP aperta nel Desktop
                                           remoto, l'unica che vede la Toshiba reindirizzata)
  porta 8767  app Trasferimenti Magazzino (documenti in export/ricevuti_trasferimenti)

e rifa' da solo le anagrafiche per i telefoni agli orari scritti in config.ini:

  [servizio]
  orari_anagrafica = 05:00, 13:00

I documenti in SAP si creano sempre dalle finestre (Acquisti SAP, Etichette SAP > Inventario,
Trasferimenti SAP), con utente e password SAP: aperte, trovano gia' pronti i documenti arrivati.

Va nella cartella del programma Etichette SAP, insieme ad acquisti.py e trasferimenti.py.
Si installa con installa_servizio.bat (parte all'accensione del server); diario in export/servizio_magazzino.log.
Per provarlo a mano: python servizio_magazzino.py   (Ctrl+C per fermarlo)
"""

import logging
import os
import sys
import threading
import time
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

ORARI_PREDEFINITI = "05:00, 13:00"
RIPROVA = 30                 # secondi tra un controllo e l'altro (porte occupate, orari dell'anagrafica)
RIPROVA_ANAGRAFICA = 600  # se l'anagrafica non riesce (SAP non ancora partito), riprova dopo 10 minuti (max 6 volte)
VECCHIA = timedelta(hours=12)  # all'avvio rifa' le anagrafiche piu' vecchie di cosi'

log = logging.getLogger("servizio")


def prepara_diario():
    cartella = os.path.join(SCRIPT_DIR, "export")
    os.makedirs(cartella, exist_ok=True)
    formato = logging.Formatter("%(asctime)s  %(message)s", "%d/%m/%Y %H:%M:%S")
    f = RotatingFileHandler(os.path.join(cartella, "servizio_magazzino.log"), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    f.setFormatter(formato)
    log.addHandler(f)
    if sys.stdout is not None and sys.stdout.isatty():
        c = logging.StreamHandler(sys.stdout)
        c.setFormatter(formato)
        log.addHandler(c)
    log.setLevel(logging.INFO)


def _testo(e):
    if isinstance(e, SystemExit):           # sap_clabel esce con sys.exit("messaggio")
        return str(e.code)
    return str(e) or type(e).__name__


def _importa(nome):
    try:
        return __import__(nome)
    except ImportError as e:
        log.info(f"{nome}.py non trovato nella cartella ({e}): la sua parte resta spenta.")
        return None


class Avviso:
    """Prende il posto della coda della finestra: scrive nel diario cosa arriva dai telefoni."""

    def __init__(self, testo):
        self.testo = testo

    def put(self, valore):
        v = str(valore)
        log.info(f"{self.testo}: {os.path.basename(v) if os.path.isabs(v) else v}")

    __call__ = put


# --------------------------------------------------------------------------
# Ricezione
# --------------------------------------------------------------------------
class Ricevitore:
    def __init__(self, nome, porta, avvio):
        self.nome, self.porta, self.avvio = nome, porta, avvio
        self.server = None
        self.avvisato = False

    def prova(self):
        """Apre la porta se non e' gia' aperta. Se e' occupata (finestra aperta con la sua ricezione) riprova piu' tardi."""
        if self.server is not None:
            return
        try:
            self.server = self.avvio()
            log.info(f"{self.nome}: ricevo dai telefoni sulla porta {self.porta}.")
            self.avvisato = False
        except OSError as e:
            if not self.avvisato:
                log.info(f"{self.nome}: porta {self.porta} occupata ({e}). Forse la finestra del programma e' aperta: "
                         f"riprovo ogni {RIPROVA} secondi.")
                self.avvisato = True


def ricevitori(cfg, inventario, etichette_rete, acquisti, trasferimenti):
    out = []
    if acquisti:
        out.append(Ricevitore("Acquisti", acquisti.PORTA,
                              lambda: acquisti.avvia_ricezione(Avviso("Acquisti: documento ricevuto"), acquisti.codice_accesso())))
    if inventario:
        cartella = cartella_inventario(cfg)

        def avvio_inventario():
            codice = inventario.codice_accesso(cartella)
            # le etichette le stampa la finestra Etichette SAP nel Desktop remoto (la Toshiba e' reindirizzata)
            extra = etichette_rete.InoltroEtichette(codice) if etichette_rete and hasattr(etichette_rete, "InoltroEtichette") else None
            return inventario.avvia_ricezione(cartella, codice, Avviso("Inventario: conteggio ricevuto"), extra=extra)
        out.append(Ricevitore("Inventario ed Etichette", inventario.PORTA, avvio_inventario))
    if trasferimenti:
        out.append(Ricevitore("Trasferimenti", trasferimenti.PORTA,
                              lambda: trasferimenti.avvia_ricezione(Avviso("Trasferimenti: documento ricevuto"), trasferimenti.codice_accesso())))
    return out


def cartella_inventario(cfg):
    """La stessa cartella che usa il programma Etichette SAP (app.py)."""
    e = cfg["etichette"] if cfg.has_section("etichette") else {}
    cartella = e.get("cartella_output", "") or os.path.join(SCRIPT_DIR, "export")
    os.makedirs(cartella, exist_ok=True)
    return cartella


# --------------------------------------------------------------------------
# Anagrafiche per i telefoni
# --------------------------------------------------------------------------
def orari(cfg):
    testo = cfg.get("servizio", "orari_anagrafica", fallback=ORARI_PREDEFINITI) if cfg.has_section("servizio") else ORARI_PREDEFINITI
    out = []
    for pezzo in testo.replace(";", ",").split(","):
        pezzo = pezzo.strip()
        if not pezzo:
            continue
        try:
            t = datetime.strptime(pezzo, "%H:%M").time()
            out.append((t.hour, t.minute))
        except ValueError:
            log.info(f"Orario dell'anagrafica non valido in config.ini: '{pezzo}' (scrivilo come 05:00).")
    return sorted(set(out))


def file_anagrafiche(cfg, inventario, acquisti, trasferimenti):
    out = []
    if acquisti:
        out.append(acquisti.FILE_ANAGRAFICA)
    if inventario:
        out.append(os.path.join(cartella_inventario(cfg), inventario.NOME_ANAGRAFICA))
    if trasferimenti:
        out.append(trasferimenti.FILE_ANAGRAFICA)
    return out


def _sostituisci(percorso, scrivi):
    """Scrive su un file temporaneo e poi lo mette al posto di quello vecchio:
    un telefono che scarica proprio in quel momento non trova mai un file a meta'."""
    os.makedirs(os.path.dirname(percorso), exist_ok=True)
    temp = percorso + ".nuovo"
    risultato = scrivi(temp)
    os.replace(temp, percorso)
    return risultato


def aggiorna_anagrafiche(cfg, s, inventario, acquisti, trasferimenti):
    inizio = time.monotonic()
    try:
        conn = s.connetti(cfg)
    except (Exception, SystemExit) as e:
        log.info(f"Anagrafiche: collegamento a SAP non riuscito ({_testo(e)}). Riprovo piu' tardi.")
        return False
    tutto_ok = True
    try:
        if acquisti:
            try:
                dati = _sostituisci(acquisti.FILE_ANAGRAFICA, lambda p: acquisti.salva_anagrafica(conn, p))
                log.info(f"Anagrafica Acquisti aggiornata: {len(dati.get('articoli', {}))} articoli.")
            except (Exception, SystemExit) as e:
                tutto_ok = False
                log.info(f"Anagrafica Acquisti non aggiornata: {_testo(e)}")
        if trasferimenti:
            try:
                dati = _sostituisci(trasferimenti.FILE_ANAGRAFICA, lambda p: trasferimenti.salva_anagrafica(conn, p))
                log.info(f"Anagrafica Trasferimenti aggiornata: {len(dati.get('articoli', {}))} articoli.")
            except (Exception, SystemExit) as e:
                tutto_ok = False
                log.info(f"Anagrafica Trasferimenti non aggiornata: {_testo(e)}")
        if inventario:
            try:
                cur = conn.cursor()
                cur.execute("SELECT CompnyName FROM OADM")
                riga = cur.fetchone()
                azienda = (riga[0] or "") if riga else ""
                percorso = os.path.join(cartella_inventario(cfg), inventario.NOME_ANAGRAFICA)
                n_art, n_bc = _sostituisci(percorso, lambda p: inventario.esporta_anagrafica(conn, p, azienda))
                log.info(f"Anagrafica Inventario aggiornata: {n_art} articoli, {n_bc} codici a barre.")
            except (Exception, SystemExit) as e:
                tutto_ok = False
                log.info(f"Anagrafica Inventario non aggiornata: {_testo(e)}")
    finally:
        for c in (conn, getattr(conn, "conn", None), getattr(conn, "_conn", None)):   # chiude il collegamento a SAP
            if c is not None and hasattr(c, "close"):
                try:
                    c.close()
                except Exception:
                    pass
                break
    log.info(f"Anagrafiche: fatto in {time.monotonic() - inizio:.0f} secondi.")
    return tutto_ok


def prossimo_orario(dopo, lista):
    """Il primo orario della lista che viene dopo l'istante 'dopo' (oggi o domani)."""
    for giorno in (0, 1):
        base = (dopo + timedelta(days=giorno)).replace(second=0, microsecond=0)
        for h, m in lista:
            t = base.replace(hour=h, minute=m)
            if t > dopo:
                return t
    return None


# --------------------------------------------------------------------------
def main():
    prepara_diario()
    log.info(f"Servizio Magazzino SAP avviato (cartella {SCRIPT_DIR}).")
    try:
        import sap_clabel as s
        cfg = s.carica_config()
    except (Exception, SystemExit) as e:
        log.info(f"Non riesco a leggere config.ini o sap_clabel.py: {_testo(e)}. Il servizio si ferma.")
        return 1
    inventario = _importa("inventario")
    etichette_rete = _importa("etichette_rete")
    acquisti = _importa("acquisti")
    trasferimenti = _importa("trasferimenti")

    lista_ric = ricevitori(cfg, inventario, etichette_rete, acquisti, trasferimenti)
    lista_orari = orari(cfg)
    if lista_orari:
        log.info("Anagrafiche automatiche alle " + ", ".join(f"{h:02d}:{m:02d}" for h, m in lista_orari) + ".")
    else:
        log.info("Anagrafiche automatiche spente (orari_anagrafica vuoto in config.ini).")

    def da_rifare():
        for p in file_anagrafiche(cfg, inventario, acquisti, trasferimenti):
            try:
                if datetime.now() - datetime.fromtimestamp(os.path.getmtime(p)) > VECCHIA:
                    return True
            except OSError:
                return True
        return False

    lavoro = {"thread": None, "esito": True, "fine": 0.0, "tentativi": 0}

    def esegui():
        lavoro["esito"] = aggiorna_anagrafiche(cfg, s, inventario, acquisti, trasferimenti)
        lavoro["fine"] = time.monotonic()
        lavoro["tentativi"] = 0 if lavoro["esito"] else lavoro["tentativi"] + 1

    def lancia_anagrafiche(motivo):
        t = lavoro["thread"]
        if t is not None and t.is_alive():
            return
        log.info(f"Anagrafiche: inizio ({motivo}).")
        t = threading.Thread(target=esegui, daemon=True)
        lavoro["thread"] = t
        t.start()

    prossimo = prossimo_orario(datetime.now(), lista_orari) if lista_orari else None
    controlla_vecchie = bool(lista_orari)
    while True:
        try:
            for r in lista_ric:
                r.prova()
            if controlla_vecchie:
                controlla_vecchie = False
                if da_rifare():
                    lancia_anagrafiche("all'avvio mancavano o erano vecchie")
            # non riuscita (es. SQL Server non ancora partito dopo un riavvio): riprova piu' tardi
            if (not lavoro["esito"] and 0 < lavoro["tentativi"] < 7 and time.monotonic() - lavoro["fine"] > RIPROVA_ANAGRAFICA
                    and not (lavoro["thread"] and lavoro["thread"].is_alive())):
                lancia_anagrafiche(f"nuovo tentativo {lavoro['tentativi']}")
            if prossimo is not None and datetime.now() >= prossimo:
                lancia_anagrafiche(f"orario {prossimo:%H:%M}")
                prossimo = prossimo_orario(datetime.now(), lista_orari)
        except Exception as e:      # il servizio non deve mai fermarsi per un errore imprevisto
            log.exception(f"Errore imprevisto: {e}")
        time.sleep(RIPROVA)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log.info("Servizio fermato a mano.")
