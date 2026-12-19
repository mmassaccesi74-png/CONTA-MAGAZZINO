#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
trasferimenti.py - Richieste di trasferimento in SAP Business One
partendo dai file dell'app Android "Trasferimenti Magazzino".

Va copiato sul server nella STESSA cartella del programma Etichette SAP
(dove ci sono sap_clabel.py e config.ini): usa lo stesso collegamento a SAP.

  1. Crea file anagrafica  -> export/anagrafica_trasferimenti.json da mandare ai telefoni
  2. Apri file del telefono -> controlla le righe con SAP
  3. Crea in SAP            -> Richiesta di trasferimento (DI API), da approvare e trasformare
                               in Trasferimento di magazzino dall'ufficio

Finche' il programma e' aperto, i telefoni collegati al Wi-Fi aziendale possono inviare i documenti
e scaricare l'anagrafica direttamente (indirizzo e codice di accesso sono scritti nella finestra).

Avvio: doppio clic su trasferimenti.bat (oppure: python trasferimenti.py)
"""

import json
import math
import os
import queue
import re
import secrets
import socket
import sys
import threading
import time
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
EXPORT_DIR = os.path.join(SCRIPT_DIR, "export")
FILE_ANAGRAFICA = os.path.join(EXPORT_DIR, "anagrafica_trasferimenti.json")
FILE_REGISTRO = os.path.join(EXPORT_DIR, "trasferimenti_creati.json")
FILE_CODICE = os.path.join(EXPORT_DIR, "trasferimenti_codice.txt")
DIR_RICEVUTI = os.path.join(EXPORT_DIR, "ricevuti_trasferimenti")
NOME_ARCHIVIO = "creati"      # sottocartella dei ricevuti con i documenti gia' creati in SAP
PORTA = 8767                  # Acquisti SAP usa la 8765, Etichette SAP la 8766

_TIPI_SQL = {11: "2012", 12: "2014", 13: "2016", 14: "2017", 15: "2019", 16: "2022"}
_OGG_RICHIESTA_TRASF = 1250000001   # BoObjectTypes.oInventoryTransferRequest
TITOLO = "Richiesta di trasferimento"


class ErroreSAP(Exception):
    pass


# --------------------------------------------------------------------------
# Lettura da SAP (SQL, sola lettura)
# --------------------------------------------------------------------------
def _righe(conn, sql, params=()):
    """Una query su un cursore nuovo, letta tutta subito.
    Con python-tds aprire un altro cursore chiude quello precedente: mai riusarne uno."""
    cur = conn.cursor()
    cur.execute(sql, tuple(params))
    return cur.fetchall()


def _a_blocchi(valori, n=500):
    valori = list(valori)
    for i in range(0, len(valori), n):
        yield valori[i:i + n]


def _num(v):
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return 0
    f = round(f, 3)
    return int(f) if f == int(f) else f


def _testo(v):
    return (v or "").strip() if isinstance(v, str) else ("" if v is None else str(v).strip())


def versione_sql(conn):
    try:
        r = _righe(conn, "SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int)")
        return int(r[0][0]) if r and r[0][0] is not None else 0
    except Exception:
        return 0


def magazzini(conn):
    try:
        return _righe(conn, "SELECT WhsCode, WhsName FROM OWHS WHERE ISNULL(Inactive, 'N') <> 'Y' ORDER BY WhsCode")
    except Exception:
        return _righe(conn, "SELECT WhsCode, WhsName FROM OWHS ORDER BY WhsCode")


def crea_anagrafica(conn):
    """Dati per l'app: articoli di magazzino con la giacenza di ogni magazzino, codici a barre, magazzini.
    Colonne articolo: [descrizione, UM di magazzino, {magazzino: giacenza}] (solo le giacenze diverse da zero)."""
    articoli = {}
    for cod, nome, um in _righe(conn, """
            SELECT ItemCode, ItemName, InvntryUom FROM OITM
            WHERE InvntItem = 'Y' AND ISNULL(frozenFor, 'N') <> 'Y'"""):
        articoli[_testo(cod)] = [_testo(nome), _testo(um), {}]

    for cod, mag, q in _righe(conn, "SELECT ItemCode, WhsCode, OnHand FROM OITW WHERE OnHand <> 0"):
        a = articoli.get(_testo(cod))
        if a is not None:
            a[2][_testo(mag)] = _num(q)

    barcode = {}
    for cod, bc in _righe(conn, "SELECT ItemCode, CodeBars FROM OITM WHERE ISNULL(CodeBars, '') <> ''"):
        if _testo(cod) in articoli:
            barcode[_testo(bc)] = _testo(cod)
    try:
        for bc, cod in _righe(conn, "SELECT BcdCode, ItemCode FROM OBCD"):
            if _testo(cod) in articoli and _testo(bc):
                barcode.setdefault(_testo(bc), _testo(cod))
    except Exception:
        pass   # versioni di SAP senza la tabella dei codici a barre multipli

    azienda, mag_pred = "", ""
    try:
        r = _righe(conn, "SELECT CompnyName, DfltWhs FROM OADM")
        if r:
            azienda, mag_pred = _testo(r[0][0]), _testo(r[0][1])
    except Exception:
        pass

    return {"formato": "anagrafica-trasferimenti-1", "azienda": azienda, "creato": datetime.now().astimezone().isoformat(timespec="seconds"),
            "magazzino_predefinito": mag_pred, "magazzini": [[_testo(c), _testo(n)] for c, n in magazzini(conn)],
            "articoli": articoli, "barcode": barcode}


def salva_anagrafica(conn, percorso=FILE_ANAGRAFICA):
    dati = crea_anagrafica(conn)
    os.makedirs(os.path.dirname(percorso), exist_ok=True)
    with open(percorso, "w", encoding="utf-8") as f:
        json.dump(dati, f, ensure_ascii=False, separators=(",", ":"))
    return dati


# --------------------------------------------------------------------------
# File del telefono
# --------------------------------------------------------------------------
def leggi_file(percorso):
    try:
        with open(percorso, encoding="utf-8-sig") as f:
            dati = json.load(f)
    except (OSError, ValueError) as e:
        raise ErroreSAP(f"Non riesco a leggere il file:\n{percorso}\n{e}")
    return valida(dati)


def valida(dati):
    if not isinstance(dati, dict) or dati.get("formato") != "documento-trasferimento-1":
        if isinstance(dati, dict) and dati.get("formato") == "documento-acquisti-1":
            raise ErroreSAP("Questo e' un documento dell'app Acquisti Magazzino: aprilo nel programma Acquisti SAP.")
        if isinstance(dati, dict) and dati.get("formato") == "conteggio-inventario-1":
            raise ErroreSAP("Questo e' un file di conteggio inventario: aprilo nel programma Etichette SAP, scheda Inventario.")
        raise ErroreSAP("Il file non e' un documento creato dall'app Trasferimenti Magazzino.")
    da, a = _testo(dati.get("da_magazzino")), _testo(dati.get("a_magazzino"))
    if not da or not a:
        raise ErroreSAP("Nel file mancano il magazzino di partenza o quello di arrivo.")
    if da.upper() == a.upper():
        raise ErroreSAP("Il magazzino di partenza e quello di arrivo sono uguali.")
    return dati


def controlla(conn, dati):
    """Verifica le righe con SAP. Ritorna (righe_ok, scartate).
    righe_ok: dict con codice, descrizione, um, quantita, giacenza (nel magazzino di partenza), avviso.
    Le righe con lo stesso articolo vengono sommate. Una quantita' oltre la giacenza non blocca la richiesta:
    viene solo segnalata, perche' la merce puo' arrivare prima che l'ufficio faccia il trasferimento."""
    righe = [r for r in dati.get("righe", []) if isinstance(r, dict)]
    da, a = _testo(dati.get("da_magazzino")), _testo(dati.get("a_magazzino"))

    esistenti = {_testo(c).upper() for c, _ in magazzini(conn)}
    problema_mag = ""
    if da.upper() not in esistenti:
        problema_mag = f"Magazzino di partenza '{da}' non trovato in SAP"
    elif a.upper() not in esistenti:
        problema_mag = f"Magazzino di arrivo '{a}' non trovato in SAP"

    # codici a barre non riconosciuti dal telefono -> codice articolo
    da_barcode = {}
    senza = sorted({_testo(r.get("barcode")) for r in righe if not _testo(r.get("codice")) and _testo(r.get("barcode"))})
    for blocco in _a_blocchi(senza):
        segni = ",".join("?" * len(blocco))
        for bc, cod in _righe(conn, f"SELECT CodeBars, ItemCode FROM OITM WHERE CodeBars IN ({segni})", blocco):
            da_barcode[_testo(bc)] = _testo(cod)
        try:
            for bc, cod in _righe(conn, f"SELECT BcdCode, ItemCode FROM OBCD WHERE BcdCode IN ({segni})", blocco):
                da_barcode.setdefault(_testo(bc), _testo(cod))
        except Exception:
            pass

    codici = sorted({_testo(r.get("codice")) or da_barcode.get(_testo(r.get("barcode")), "") for r in righe} - {""})
    art = {}
    for blocco in _a_blocchi(codici):
        segni = ",".join("?" * len(blocco))
        for c, nome, um, magaz, bloccato in _righe(conn, f"""
                SELECT ItemCode, ItemName, InvntryUom, InvntItem, ISNULL(frozenFor, 'N')
                FROM OITM WHERE ItemCode IN ({segni})""", blocco):
            art[_testo(c).upper()] = [_testo(c), _testo(nome), _testo(um), _testo(magaz), _testo(bloccato), 0]
        for c, q in _righe(conn, f"SELECT ItemCode, OnHand FROM OITW WHERE WhsCode = ? AND ItemCode IN ({segni})", [da] + blocco):
            x = art.get(_testo(c).upper())
            if x:
                x[5] = float(q or 0)

    ok, scartate = {}, []
    for r in righe:
        cod_tel, bc = _testo(r.get("codice")), _testo(r.get("barcode"))
        mostra = cod_tel or bc
        try:
            q = float(r.get("quantita") or 0)
        except (TypeError, ValueError):
            q = 0

        def scarta(motivo, _r=r, _m=mostra, _q=q):
            scartate.append({"codice": _m, "descrizione": _testo(_r.get("descrizione")), "quantita": _q, "motivo": motivo})

        if q <= 0 or math.isnan(q):
            scarta("Quantita' non valida"); continue
        if problema_mag:
            scarta(problema_mag); continue
        x = art.get((cod_tel or da_barcode.get(bc, "")).upper())
        if not x:
            scarta("Codice a barre non trovato in SAP" if not cod_tel else "Articolo non trovato in SAP"); continue
        if x[3] != "Y":
            scarta("In SAP non e' un articolo di magazzino"); continue
        if x[4] == "Y":
            scarta("Articolo bloccato (inattivo) in SAP"); continue

        if x[0] in ok:
            ok[x[0]]["quantita"] += q
        else:
            ok[x[0]] = {"codice": x[0], "descrizione": x[1], "um": x[2], "quantita": q, "giacenza": x[5]}
    righe_ok = sorted(ok.values(), key=lambda y: y["codice"])
    for y in righe_ok:
        y["avviso"] = f"Oltre la giacenza in {da} ({_q(y['giacenza'])})" if y["quantita"] > y["giacenza"] + 1e-9 else ""
    return righe_ok, scartate


def piano(dati, righe_ok):
    """Il documento da creare: una sola Richiesta di trasferimento."""
    if not righe_ok:
        return None
    note = _testo(dati.get("note"))
    firma = "App Trasferimenti: " + " - ".join(x for x in (_testo(dati.get("nome")), _testo(dati.get("operatore"))) if x)
    return {"da": _testo(dati.get("da_magazzino")), "a": _testo(dati.get("a_magazzino")),
            "commento": (f"{note} [{firma}]" if note else firma)[:254], "righe": righe_ok}


# --------------------------------------------------------------------------
# Registro dei documenti gia' creati (per non creare due volte lo stesso)
# --------------------------------------------------------------------------
def _chiave_file(dati):
    # l'identificativo del documento sul telefono: se viene inviato due volte, il programma se ne accorge
    return str(dati.get("id") or dati.get("esportato") or "")


def leggi_registro():
    try:
        with open(FILE_REGISTRO, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def segna_creato(dati, creato):
    reg = leggi_registro()
    reg[_chiave_file(dati)] = {"quando": datetime.now().isoformat(timespec="seconds"), "nome": dati.get("nome", ""),
                               "documenti": [f"{creato['titolo']} n. {creato['numero']}"]}
    os.makedirs(EXPORT_DIR, exist_ok=True)
    with open(FILE_REGISTRO, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=1)


# --------------------------------------------------------------------------
# Creazione del documento in SAP (DI API)
# --------------------------------------------------------------------------
def _testo_errore_com(e):
    try:
        info = getattr(e, "excepinfo", None)
        if info and len(info) > 2 and info[2]:
            return str(info[2]).strip()
    except Exception:
        pass
    return str(e)


def _data_com(d):
    # mezzogiorno: SAP usa solo il giorno, e cosi' un eventuale scarto di fuso orario non lo cambia
    return datetime(d.year, d.month, d.day, 12, 0, 0)


def crea_richiesta(sap_cfg, utente, password, vers_sql, doc):
    """Crea in SAP la Richiesta di trasferimento del piano.
    Ritorna un dict: titolo, numero (DocNum), doc_entry, righe."""
    if not doc:
        raise ErroreSAP("Non ci sono righe valide da mandare in SAP.")
    try:
        import pythoncom
        from win32com.client import gencache, constants
    except ImportError:
        raise ErroreSAP("La creazione del documento funziona solo su Windows con pywin32 installato.")

    pythoncom.CoInitialize()
    try:
        try:
            comp = gencache.EnsureDispatch("SAPbobsCOM.Company")
        except Exception as e:
            raise ErroreSAP("DI API di SAP Business One non trovata su questo computer.\n"
                            "Usa il programma sul server SAP (dove e' installato il client SAP).\n"
                            f"Dettaglio: {_testo_errore_com(e)}")
        anno_sql = (sap_cfg.get("tipo_server_sql", "") or _TIPI_SQL.get(vers_sql, "")).strip()
        try:
            tipo = getattr(constants, f"dst_MSSQL{anno_sql}")
        except AttributeError:
            raise ErroreSAP(f"Versione di SQL Server non riconosciuta ({vers_sql}). "
                            "Indica in config.ini, sezione [sap], la riga: tipo_server_sql = 2019 (o 2016, 2017, 2022).")
        server = sap_cfg.get("server", "")
        comp.Server = server
        comp.CompanyDB = sap_cfg.get("database", "")
        comp.DbServerType = tipo
        comp.UserName = utente
        comp.Password = password
        if str(sap_cfg.get("autenticazione_windows", "no")).lower() in ("si", "sì", "yes", "true", "1"):
            comp.UseTrusted = True
        else:
            comp.UseTrusted = False
            comp.DbUserName = sap_cfg.get("utente", "")
            comp.DbPassword = sap_cfg.get("password", "")
        licenze = sap_cfg.get("license_server", "") or f"{server.split(chr(92))[0]}:30000"
        try:
            comp.LicenseServer = licenze
        except Exception:
            pass
        sld = sap_cfg.get("sld_server", "")
        if sld:
            try:
                comp.SLDServer = sld
            except Exception:
                pass
        try:
            comp.language = constants.ln_Italian
        except Exception:
            pass

        if comp.Connect() != 0:
            raise ErroreSAP(f"Accesso a SAP non riuscito: {comp.GetLastErrorDescription()}")
        try:
            oggi = _data_com(date.today())
            richiesta = comp.GetBusinessObject(_OGG_RICHIESTA_TRASF)
            richiesta.DocDate = oggi
            richiesta.TaxDate = oggi
            try:
                richiesta.DueDate = oggi
            except Exception:
                pass
            try:
                richiesta.FromWarehouse = doc["da"]
                richiesta.ToWarehouse = doc["a"]
            except Exception:
                pass   # versioni di SAP senza magazzini in testata: bastano quelli delle righe
            if doc["commento"]:
                richiesta.Comments = doc["commento"]
            for i, r in enumerate(doc["righe"]):
                if i:
                    richiesta.Lines.Add()
                richiesta.Lines.ItemCode = r["codice"]
                richiesta.Lines.Quantity = float(r["quantita"])
                richiesta.Lines.FromWarehouseCode = doc["da"]
                richiesta.Lines.WarehouseCode = doc["a"]
            try:
                esito = richiesta.Add()
            except Exception as e:
                raise ErroreSAP(f"SAP ha rifiutato la {TITOLO}: {_testo_errore_com(e)}")
            if esito != 0:
                raise ErroreSAP(f"SAP ha rifiutato la {TITOLO}: {comp.GetLastErrorDescription()}")
            entry = int(comp.GetNewObjectKey())
            numero = entry
            try:
                if richiesta.GetByKey(entry):
                    numero = richiesta.DocNum
            except Exception:
                pass
            return {"titolo": TITOLO, "numero": numero, "doc_entry": entry, "righe": len(doc["righe"])}
        finally:
            try:
                comp.Disconnect()
            except Exception:
                pass
    finally:
        pythoncom.CoUninitialize()


# --------------------------------------------------------------------------
# Ricezione diretta dai telefoni (Wi-Fi aziendale)
# --------------------------------------------------------------------------
def codice_accesso():
    """Codice a 6 cifre che i telefoni devono conoscere: creato la prima volta, poi sempre lo stesso."""
    try:
        with open(FILE_CODICE, encoding="utf-8") as f:
            c = f.read().strip()
        if c:
            return c
    except OSError:
        pass
    c = f"{secrets.randbelow(900000) + 100000}"
    os.makedirs(EXPORT_DIR, exist_ok=True)
    with open(FILE_CODICE, "w", encoding="utf-8") as f:
        f.write(c)
    return c


def indirizzo_locale():
    """L'indirizzo di questo computer sulla rete aziendale."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))   # non spedisce nulla: serve solo a sapere quale scheda di rete si usa
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "?"


def parti_anagrafica(dati, n_art=6000, n_bc=20000):
    """L'anagrafica divisa in pezzi piccoli, piu' leggeri da scaricare per il telefono.
    Il pezzo 0 contiene tutto tranne articoli e codici a barre, piu' il numero dei pezzi."""
    parti = [{k: v for k, v in dati.items() if k not in ("articoli", "barcode")}]
    for nome, n in (("articoli", n_art), ("barcode", n_bc)):
        voci = list(dati.get(nome, {}).items())
        for i in range(0, len(voci), n):
            parti.append({nome: dict(voci[i:i + n])})
    parti[0]["parti"] = len(parti)
    return parti


def salva_ricevuto(dati):
    """Salva un documento arrivato da un telefono. Un nuovo invio dello stesso documento sostituisce il precedente."""
    valida(dati)
    gia = leggi_registro().get(_chiave_file(dati))
    if gia:
        raise ErroreSAP("Questo documento e' gia' stato creato in SAP (" + ", ".join(gia.get("documenti", [])) +
                        "). Per trasferire altro crea un documento nuovo nell'app.")
    dati = {k: v for k, v in dati.items() if not k.startswith("_")}
    dati["ricevuto"] = datetime.now().isoformat(timespec="seconds")
    nome = re.sub(r"[^A-Za-z0-9_-]", "", str(dati.get("id", ""))) or datetime.now().strftime("%Y%m%d%H%M%S")
    os.makedirs(DIR_RICEVUTI, exist_ok=True)
    percorso = os.path.join(DIR_RICEVUTI, f"{nome}.json")
    with open(percorso, "w", encoding="utf-8") as f:
        json.dump(dati, f, ensure_ascii=False, indent=1)
    return percorso


def archivia(percorso):
    """Toglie dall'elenco un documento ricevuto, conservandolo nella sottocartella dei creati."""
    if os.path.dirname(os.path.abspath(percorso)) != os.path.abspath(DIR_RICEVUTI):
        return False          # file aperto a mano da un'altra cartella: non si tocca
    arch = os.path.join(DIR_RICEVUTI, NOME_ARCHIVIO)
    try:
        os.makedirs(arch, exist_ok=True)
        os.replace(percorso, os.path.join(arch, datetime.now().strftime("%Y%m%d_%H%M%S_") + os.path.basename(percorso)))
        return True
    except OSError:
        return False


def elenco_ricevuti(massimo=60):
    """[(percorso, dati)] dei documenti ricevuti ancora da creare in SAP, dal piu' recente.
    Quelli che risultano gia' creati vengono archiviati e non compaiono."""
    reg = leggi_registro()
    try:
        nomi = [os.path.join(DIR_RICEVUTI, n) for n in os.listdir(DIR_RICEVUTI) if n.lower().endswith(".json")]
    except OSError:
        return []
    out = []
    for p in sorted(nomi, key=os.path.getmtime, reverse=True)[:massimo]:
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and _chiave_file(d) in reg:
            archivia(p)
        elif isinstance(d, dict):
            out.append((p, d))
    return out


def avvia_ricezione(coda, codice, porta=PORTA, file_anagrafica=None):
    """Avvia in sottofondo il servizio che riceve dai telefoni. Ritorna il server (server.shutdown() per fermarlo)."""
    cache = {"mtime": None, "parti": None}
    blocco = threading.Lock()
    sbagliati = {}     # indirizzo -> [numero di codici sbagliati, fino a quando e' sospeso]
    MAX_SBAGLIATI, SOSPENSIONE = 5, 60

    def anagrafica():
        percorso = file_anagrafica or FILE_ANAGRAFICA
        with blocco:
            m = os.path.getmtime(percorso)     # OSError se non e' mai stata creata
            if cache["mtime"] != m:
                with open(percorso, encoding="utf-8") as f:
                    cache["parti"] = [json.dumps(p, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                                      for p in parti_anagrafica(json.load(f))]
                cache["mtime"] = m
            return cache["parti"]

    class Gestore(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30          # chiude i collegamenti rimasti aperti senza far nulla

        def log_message(self, *a):
            pass

        def _rispondi(self, stato, corpo):
            if not isinstance(corpo, bytes):
                corpo = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
            self.send_response(stato)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Codice")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(corpo)

        def _autorizzato(self):
            # dopo 5 codici sbagliati di fila l'indirizzo aspetta un minuto: provare tutti i codici diventa impraticabile
            ip, ora = self.client_address[0], time.monotonic()
            with blocco:
                n, fino = sbagliati.get(ip, (0, 0))
                if ora < fino:
                    sospeso = True
                else:
                    sospeso = False
                    if secrets.compare_digest((self.headers.get("X-Codice") or "").strip().encode(), codice.encode()):
                        sbagliati.pop(ip, None)
                        return True
                    n += 1
                    sbagliati[ip] = (0, ora + SOSPENSIONE) if n >= MAX_SBAGLIATI else (n, 0)
                    if len(sbagliati) > 5000:
                        sbagliati.clear()
            self.close_connection = True
            if sospeso:
                self._rispondi(429, {"errore": "Troppi codici sbagliati: aspetta un minuto e riprova."})
            else:
                self._rispondi(403, {"errore": "Codice di accesso sbagliato: e' scritto nella finestra del programma Trasferimenti SAP."})
            return False

        def do_OPTIONS(self):
            self._rispondi(204, b"")

        def do_GET(self):
            if not self._autorizzato():
                return
            percorso = self.path.split("?")[0].rstrip("/")
            if percorso == "/ping":
                return self._rispondi(200, {"ok": True, "programma": "trasferimenti-sap"})
            m = re.fullmatch(r"/anagrafica/(\d+)", percorso)
            if m:
                try:
                    parti = anagrafica()
                except (OSError, ValueError):
                    return self._rispondi(404, {"errore": "Sul server non c'e' ancora l'anagrafica: premi 'Crea file anagrafica' nel programma Trasferimenti SAP."})
                i = int(m.group(1))
                if i < len(parti):
                    return self._rispondi(200, parti[i])
            self._rispondi(404, {"errore": "Richiesta non riconosciuta."})

        def do_POST(self):
            try:
                lung = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                lung = 0
            corpo = self.rfile.read(lung) if 0 < lung <= 5_000_000 else b""
            if lung > 5_000_000:
                self.close_connection = True
            if not self._autorizzato():
                return
            if self.path.split("?")[0].rstrip("/") != "/documento":
                return self._rispondi(404, {"errore": "Richiesta non riconosciuta."})
            try:
                dati = json.loads(corpo.decode("utf-8"))
                percorso = salva_ricevuto(dati)
            except ErroreSAP as e:
                return self._rispondi(400, {"errore": str(e)})
            except (ValueError, OSError) as e:
                return self._rispondi(400, {"errore": f"Documento non valido: {e}"})
            coda.put(percorso)
            self._rispondi(200, {"ok": True, "righe": len(dati.get("righe", []))})

    class Server(ThreadingHTTPServer):
        allow_reuse_address = False     # su Windows permetterebbe a due programmi di ascoltare sulla stessa porta

        def server_bind(self):
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):     # solo Windows: la porta e' di un programma solo
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

        def handle_error(self, request, client_address):
            pass   # collegamenti interrotti dal telefono: niente righe di errore nella finestra nera

    server = Server(("0.0.0.0", porta), Gestore)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def servizio_in_ascolto(codice, porta=PORTA):
    """True se sulla porta risponde gia' qualcuno: di solito il Servizio Magazzino SAP, che riceve al posto della finestra."""
    import urllib.error
    import urllib.request
    try:
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{porta}/ping", headers={"X-Codice": codice}), timeout=3)
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def osserva_ricevuti(coda, ogni=2.0):
    """Quando riceve il servizio: mette in coda i documenti nuovi (o inviati di nuovo) che compaiono nella cartella dei ricevuti."""
    def nomi():
        try:
            return {(n, os.path.getmtime(os.path.join(DIR_RICEVUTI, n))) for n in os.listdir(DIR_RICEVUTI) if n.lower().endswith(".json")}
        except OSError:
            return set()

    def giro():
        visti = nomi()
        while True:
            time.sleep(ogni)
            ora = nomi()
            for n, _ in sorted(ora - visti):
                coda.put(os.path.join(DIR_RICEVUTI, n))
            visti = ora
    threading.Thread(target=giro, daemon=True).start()


# --------------------------------------------------------------------------
# Finestra
# --------------------------------------------------------------------------
def _collega():
    """Usa config.ini e il collegamento del programma Etichette SAP (sap_clabel.py)."""
    try:
        import sap_clabel
    except ImportError:
        raise ErroreSAP("Non trovo sap_clabel.py: copia trasferimenti.py nella cartella del programma Etichette SAP.")
    try:
        cfg = sap_clabel.carica_config()
        return cfg, sap_clabel.connetti(cfg)
    except SystemExit as e:
        raise ErroreSAP(str(e) or "Collegamento a SAP non riuscito.")
    except Exception as e:
        raise ErroreSAP(f"Collegamento a SAP non riuscito:\n{e}")


def _q(v):
    return f"{v:g}".replace(".", ",")


def main():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    stato = {"cfg": None, "conn": None, "dati": None, "percorso": "", "ok": [], "scartate": [], "piano": None}

    def collega():
        if stato["conn"] is None:
            stato["cfg"], stato["conn"] = _collega()
        return stato["conn"]

    def occupato(si):
        fin.config(cursor="watch" if si else "")
        fin.update_idletasks()

    def fai(azione):
        def esegui():
            occupato(True)
            try:
                azione()
            except ErroreSAP as e:
                messagebox.showerror("Trasferimenti SAP", str(e))
            except Exception as e:
                stato["conn"] = None    # al prossimo tentativo si ricollega
                messagebox.showerror("Trasferimenti SAP", f"Errore imprevisto:\n{e}")
            finally:
                occupato(False)
        return esegui

    def anagrafica():
        dati = salva_anagrafica(collega())
        info.set(f"Anagrafica creata: {len(dati['articoli'])} articoli, {len(dati['magazzini'])} magazzini.")
        messagebox.showinfo("Trasferimenti SAP", "File creato:\n" + FILE_ANAGRAFICA +
                            "\n\nI telefoni collegati al Wi-Fi la scaricano da Impostazioni > Scarica anagrafica dal server.\n"
                            "Altrimenti manda il file (WhatsApp, email, Drive) e caricalo nell'app.")

    def mostra():
        tab.delete(*tab.get_children())
        dati, p = stato["dati"], stato["piano"]
        if p:
            testa = tab.insert("", "end", text=f"{TITOLO}: da {p['da']} a {p['a']}", values=("", "", "", f"{len(p['righe'])} righe"),
                               open=True, tags=("testa",))
            for r in p["righe"]:
                tab.insert(testa, "end", text=r["codice"], values=(r["descrizione"], _q(r["quantita"]), r["um"], r["avviso"] or "OK"),
                           tags=(("avviso",) if r["avviso"] else ()))
        if stato["scartate"]:
            testa = tab.insert("", "end", text="Righe scartate (non vanno in SAP)", values=("", "", "", f"{len(stato['scartate'])} righe"), open=True, tags=("scarto",))
            for r in stato["scartate"]:
                tab.insert(testa, "end", text=r["codice"], values=(r["descrizione"], _q(r["quantita"]), "", r["motivo"]), tags=("scarto",))
        avvisi = sum(1 for r in stato["ok"] if r["avviso"])
        info.set(f"\"{dati.get('nome', '')}\" di {dati.get('operatore') or 'telefono'} · da {dati.get('da_magazzino', '')} a {dati.get('a_magazzino', '')} · "
                 f"{len(stato['ok'])} righe valide, {len(stato['scartate'])} scartate"
                 + (f", {avvisi} oltre la giacenza" if avvisi else "")
                 + (f" · Note: {dati['note']}" if dati.get("note") else ""))
        b_crea.config(state="normal" if p else "disabled", text=f"Crea {TITOLO} in SAP")

    def carica(percorso):
        dati = leggi_file(percorso)
        ok, scartate = controlla(collega(), dati)
        stato.update(dati=dati, percorso=percorso, ok=ok, scartate=scartate, piano=piano(dati, ok))
        mostra()

    def apri():
        percorso = filedialog.askopenfilename(title="File dell'app Trasferimenti Magazzino", filetypes=[("File trasferimenti", "*.json"), ("Tutti i file", "*.*")])
        if percorso:
            carica(percorso)

    ricevuti = []

    def aggiorna_ricevuti():
        ricevuti[:] = elenco_ricevuti()
        lista.delete(0, "end")
        for _, d in ricevuti:
            quando = str(d.get("ricevuto", ""))[5:16].replace("T", " ")
            quando = f"{quando[3:5]}/{quando[0:2]} {quando[6:]}" if len(quando) >= 11 else quando
            lista.insert("end", f"{quando}  {d.get('da_magazzino', '?')} > {d.get('a_magazzino', '?')} - "
                                f"{d.get('operatore') or 'telefono'} ({len(d.get('righe', []))} righe)")

    def elimina_ricevuto():
        sel = lista.curselection()
        if not sel or sel[0] >= len(ricevuti):
            raise ErroreSAP("Fai prima clic sul documento da eliminare, nell'elenco a sinistra.")
        percorso, d = ricevuti[sel[0]]
        if not messagebox.askyesno("Trasferimenti SAP", f"Elimino dall'elenco il documento \"{d.get('nome', '')}\" di {d.get('operatore') or 'telefono'}?\n"
                                                        "Non verra' creato in SAP. Sul telefono resta.", default="no"):
            return
        try:
            os.remove(percorso)
        except OSError as e:
            raise ErroreSAP(f"Non riesco a eliminare il file:\n{e}")
        if stato["percorso"] == percorso:
            stato.update(dati=None, percorso="", ok=[], scartate=[], piano=None)
            tab.delete(*tab.get_children())
            b_crea.config(state="disabled", text="3. Crea in SAP")
            info.set("Documento eliminato dall'elenco.")
        aggiorna_ricevuti()

    def scegli_ricevuto(_evento=None):
        sel = lista.curselection()
        if sel and sel[0] < len(ricevuti):
            fai(lambda: carica(ricevuti[sel[0]][0]))()

    def controlla_coda():
        arrivati = 0
        try:
            while True:
                coda.get_nowait()
                arrivati += 1
        except queue.Empty:
            pass
        if arrivati:
            aggiorna_ricevuti()
            fin.bell()
            d = ricevuti[0][1] if ricevuti else {}
            info.set(f"Arrivato dal telefono di {d.get('operatore') or '?'}: trasferimento da {d.get('da_magazzino', '?')} a {d.get('a_magazzino', '?')} "
                     f"\"{d.get('nome', '')}\". Fai clic sul documento nell'elenco a sinistra per controllarlo.")
        fin.after(1000, controlla_coda)

    def crea():
        dati = stato["dati"]
        if not dati or not stato["piano"]:
            return
        if not utente.get().strip() or not password.get():
            raise ErroreSAP("Scrivi utente e password di SAP Business One.")
        gia = leggi_registro().get(_chiave_file(dati))
        if gia and not messagebox.askyesno("Trasferimenti SAP", "Da questo file e' gia' stata creata in SAP:\n" + "\n".join(gia.get("documenti", [])) +
                                           f"\n({gia.get('quando', '')})\n\nVuoi crearla di nuovo?", default="no"):
            return
        if stato["scartate"] and not messagebox.askyesno("Trasferimenti SAP", f"{len(stato['scartate'])} righe sono scartate e NON andranno in SAP.\nContinuo con le altre?"):
            return
        avvisi = [r for r in stato["ok"] if r["avviso"]]
        if avvisi and not messagebox.askyesno("Trasferimenti SAP", f"{len(avvisi)} righe chiedono piu' della giacenza del magazzino di partenza "
                                              f"(es. {avvisi[0]['codice']}: {_q(avvisi[0]['quantita'])} su {_q(avvisi[0]['giacenza'])}).\n"
                                              "La richiesta si puo' creare lo stesso. Continuo?"):
            return
        conn = collega()
        creato = crea_richiesta(stato["cfg"]["sap"], utente.get().strip(), password.get(), versione_sql(conn), stato["piano"])
        segna_creato(dati, creato)
        aggiorna_ricevuti()        # il documento creato esce dall'elenco e finisce nell'archivio
        stato["piano"] = None      # lo stesso documento non si puo' creare una seconda volta
        testo = f"{creato['titolo']} n. {creato['numero']} ({creato['righe']} righe)"
        b_crea.config(state="disabled")
        info.set("Creato in SAP: " + testo)
        messagebox.showinfo("Trasferimenti SAP", "Creato in SAP:\n\n" + testo +
                            "\n\nLo trovi in Gestione magazzino > Transazioni di magazzino > Richiesta di trasferimento.\n"
                            "Da li' l'ufficio lo copia in un Trasferimento di magazzino quando la merce si sposta.")

    fin = tk.Tk()
    fin.title("Trasferimenti SAP - richieste di trasferimento dall'app Trasferimenti Magazzino")
    fin.geometry("1180x640")
    fin.minsize(900, 480)

    alto = ttk.Frame(fin, padding=10)
    alto.pack(fill="x")
    ttk.Button(alto, text="1. Crea file anagrafica", command=fai(anagrafica)).pack(side="left")
    ttk.Button(alto, text="2. Apri file del telefono", command=fai(apri)).pack(side="left", padx=8)
    rete = tk.StringVar()
    ttk.Label(alto, textvariable=rete, font=("Segoe UI", 10, "bold")).pack(side="right")

    info = tk.StringVar(value="Crea il file anagrafica per i telefoni, oppure apri un documento ricevuto dall'app.")
    ttk.Label(fin, textvariable=info, padding=(10, 0, 10, 8), wraplength=1140, justify="left").pack(fill="x")

    centro = ttk.Frame(fin, padding=(10, 0))
    centro.pack(fill="both", expand=True)
    sinistra = ttk.Frame(centro)
    sinistra.pack(side="left", fill="y", padx=(0, 8))
    ttk.Label(sinistra, text="Ricevuti dai telefoni, da creare in SAP").pack(anchor="w")
    ttk.Button(sinistra, text="Elimina dall'elenco", command=fai(elimina_ricevuto)).pack(side="bottom", anchor="w", pady=(6, 0))
    lista = tk.Listbox(sinistra, width=44, activestyle="none", exportselection=False)
    lista.pack(fill="both", expand=True)
    lista.bind("<<ListboxSelect>>", scegli_ricevuto)
    tab = ttk.Treeview(centro, columns=("desc", "qta", "um", "stato"), selectmode="browse")
    for col, titolo, larg, anc in (("#0", "Documento / Articolo", 260, "w"), ("desc", "Descrizione", 380, "w"), ("qta", "Quantita'", 80, "e"),
                                   ("um", "UM", 60, "w"), ("stato", "Esito", 240, "w")):
        tab.heading(col, text=titolo)
        tab.column(col, width=larg, anchor=anc, stretch=col in ("#0", "desc", "stato"))
    tab.tag_configure("testa", font=("Segoe UI", 9, "bold"))
    tab.tag_configure("scarto", foreground="#b3261e")
    tab.tag_configure("avviso", foreground="#9a5b00")
    barra = ttk.Scrollbar(centro, orient="vertical", command=tab.yview)
    tab.configure(yscrollcommand=barra.set)
    tab.pack(side="left", fill="both", expand=True)
    barra.pack(side="left", fill="y")

    basso = ttk.Frame(fin, padding=10)
    basso.pack(fill="x")
    ttk.Label(basso, text="Utente SAP").pack(side="left")
    utente = ttk.Entry(basso, width=16)
    utente.pack(side="left", padx=(4, 12))
    ttk.Label(basso, text="Password").pack(side="left")
    password = ttk.Entry(basso, width=16, show="*")
    password.pack(side="left", padx=(4, 12))
    b_crea = ttk.Button(basso, text="3. Crea in SAP", command=fai(crea), state="disabled")
    b_crea.pack(side="right")

    coda = queue.Queue()
    codice = codice_accesso()
    try:
        avvia_ricezione(coda, codice)
        rete.set(f"Per i telefoni:  indirizzo {indirizzo_locale()}:{PORTA}   codice {codice}")
    except OSError as e:
        if servizio_in_ascolto(codice):
            osserva_ricevuti(coda)      # riceve il Servizio Magazzino SAP: la finestra guarda la cartella dei ricevuti
            rete.set(f"Per i telefoni:  indirizzo {indirizzo_locale()}:{PORTA}   codice {codice}   (riceve il servizio)")
        else:
            rete.set("Ricezione dai telefoni non attiva")
            info.set(f"Non riesco ad aprire la porta {PORTA} per ricevere dai telefoni ({e}). Forse il programma e' gia' aperto in un'altra finestra. "
                 "I file si possono comunque aprire a mano.")
    aggiorna_ricevuti()
    fin.after(1000, controlla_coda)
    fin.mainloop()


if __name__ == "__main__":
    main()
