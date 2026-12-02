#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
whatsapp_sap.py - Invio su WhatsApp di documenti e messaggi presi da SAP Business One.

Va copiato sul server nella STESSA cartella del programma Etichette SAP
(dove ci sono sap_clabel.py e config.ini): usa lo stesso collegamento a SAP, in sola lettura.

  Documenti    Offerte, Ordini cliente, DDT e Fatture: testo pronto + il PDF ufficiale di SAP
               (esportato da SAP in una cartella: il programma lo trova dal numero del documento).
  Solleciti    Clienti con fatture scadute: elenco, importi e totale nel messaggio.
  Merce pronta Ordini cliente aperti con la merce disponibile in magazzino (tutta o in parte).

Il programma non invia niente da solo: apre la chat del cliente in WhatsApp sul PC con il testo
gia' scritto e mette il PDF negli appunti. Tu premi Invio, poi Ctrl+V e Invio per il PDF.

Avvio: doppio clic su whatsapp.bat (oppure: python whatsapp_sap.py)
"""

import csv
import json
import os
import re
import struct
import subprocess
import sys
import webbrowser
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
EXPORT_DIR = os.path.join(SCRIPT_DIR, "export")
FILE_IMPOSTAZIONI = os.path.join(EXPORT_DIR, "whatsapp_impostazioni.json")
FILE_REGISTRO = os.path.join(EXPORT_DIR, "whatsapp_inviati.csv")
TITOLO = "WhatsApp SAP"

# tipo -> (tabella testata, tabella righe, nome, parole che possono comparire nel nome del PDF)
DOCUMENTI = {
    "offerta": ("OQUT", "QUT1", "Offerta cliente", ("offerta", "preventivo", "quotation", "quote")),
    "ordine":  ("ORDR", "RDR1", "Ordine cliente", ("ordine", "conferma", "order")),
    "ddt":     ("ODLN", "DLN1", "DDT (consegna)", ("ddt", "consegna", "trasporto", "bolla", "delivery")),
    "fattura": ("OINV", "INV1", "Fattura cliente", ("fattura", "invoice", "fatt")),
}
CARTELLA_PDF_PREDEFINITA = os.path.join(EXPORT_DIR, "pdf")
DIR_CONVERTITI = os.path.join(EXPORT_DIR, "pdf_convertiti")     # PDF creati dai documenti Word
ESTENSIONI = (".pdf", ".docx", ".doc")
MAX_FILE_INDICE = 30000

MODELLI = {
    "offerta": "Buongiorno {cliente},\nin allegato la nostra offerta n. {numero} del {data}{rif}.\n"
               "Restiamo a disposizione per qualsiasi chiarimento.\n\n{azienda}",
    "ordine": "Buongiorno {cliente},\nin allegato la conferma del vostro ordine n. {numero} del {data}{rif}, "
              "totale {totale}.\nVi preghiamo di verificarla e di segnalarci eventuali correzioni.\n\n{azienda}",
    "ddt": "Buongiorno {cliente},\nin allegato il documento di trasporto n. {numero} del {data}{rif}.\n\n{azienda}",
    "fattura": "Buongiorno {cliente},\nin allegato la fattura n. {numero} del {data}, totale {totale}, "
               "con scadenza {scadenza}.\n\n{azienda}",
    "sollecito": "Buongiorno {cliente},\ndai nostri archivi risultano scadute le seguenti fatture:\n{elenco}\n"
                 "Totale da saldare: {totale}.\n\nVi chiediamo cortesemente di provvedere al pagamento. "
                 "Se lo avete già effettuato, ignorate questo messaggio.\nGrazie,\n{azienda}",
    "pronto": "Buongiorno {cliente},\nla merce del vostro ordine n. {numero} del {data}{rif} è pronta.\n"
              "Vi contatteremo per la consegna, oppure potete passare a ritirarla.\n\n{azienda}",
    "parziale": "Buongiorno {cliente},\nè arrivata parte della merce del vostro ordine n. {numero} del {data}{rif}:\n"
                "{elenco}\nFateci sapere se preferite ritirarla subito o attendere il resto.\n\n{azienda}",
}
SEGNAPOSTO = ("{cliente} {contatto} {numero} {data} {totale} {rif} {scadenza} {azienda} {elenco}")
NOMI_MODELLI = {"offerta": "Offerta cliente", "ordine": "Ordine cliente", "ddt": "DDT", "fattura": "Fattura cliente",
                "sollecito": "Sollecito di pagamento", "pronto": "Merce pronta (ordine completo)",
                "parziale": "Merce arrivata in parte"}


class ErroreSAP(Exception):
    pass


# --------------------------------------------------------------------------
# Formati
# --------------------------------------------------------------------------
def euro(v, valuta="EUR"):
    v = Decimal(str(v or 0)).quantize(Decimal("0.01"))
    testo = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    segno = "-" if v < 0 else ""
    if not valuta or valuta.upper() in ("EUR", "€"):
        return f"{segno}€ {testo}"
    return f"{segno}{testo} {valuta}"


def gg(d):
    if not d:
        return ""
    return d.strftime("%d/%m/%Y") if hasattr(d, "strftime") else str(d)[:10]


def leggi_data(testo):
    testo = (testo or "").strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(testo, fmt).date()
        except ValueError:
            pass
    raise ErroreSAP(f"Data non valida: \"{testo}\". Scrivila come 31/12/2026.")


def quantita(v):
    v = Decimal(str(v or 0))
    return f"{v.normalize():f}".replace(".", ",") if v == v.to_integral() else f"{v:.3f}".rstrip("0").replace(".", ",")


def numero_whatsapp(testo, prefisso="39"):
    """Numero in formato internazionale senza '+' (es. 393331234567), oppure '' se non sembra un numero."""
    testo = (testo or "").strip()
    cifre = re.sub(r"\D", "", testo)
    if len(cifre) < 6:
        return ""
    if testo.startswith("+"):
        return cifre
    if cifre.startswith("00"):
        return cifre[2:]
    if prefisso and len(cifre) <= 10:          # numero nazionale (es. 333 1234567): si aggiunge il prefisso
        return prefisso + cifre
    return cifre


def sembra_fisso(numero, prefisso="39"):
    """In Italia i cellulari iniziano con 3: un numero che inizia con 0 e' quasi sempre un fisso."""
    return prefisso == "39" and numero.startswith("390")


def compila(modello, valori):
    """Sostituisce i {segnaposto}; quelli sconosciuti restano come sono (cosi' un errore nel modello si vede)."""
    def sost(m):
        k = m.group(1)
        return str(valori[k]) if k in valori else m.group(0)
    return re.sub(r"\{([a-z_]+)\}", sost, modello).strip()


# --------------------------------------------------------------------------
# Impostazioni e registro
# --------------------------------------------------------------------------
def impostazioni():
    imp = {"azienda": "", "cartella_pdf": CARTELLA_PDF_PREDEFINITA, "sottocartelle": True, "prefisso": "39",
           "modo": "desktop", "modelli": dict(MODELLI)}
    try:
        with open(FILE_IMPOSTAZIONI, encoding="utf-8") as f:
            salvate = json.load(f)
        modelli = dict(MODELLI)
        modelli.update({k: v for k, v in (salvate.get("modelli") or {}).items() if k in MODELLI and str(v).strip()})
        imp.update({k: v for k, v in salvate.items() if k in imp and k != "modelli"})
        imp["modelli"] = modelli
    except (OSError, ValueError):
        pass
    return imp


def salva_impostazioni(imp):
    os.makedirs(EXPORT_DIR, exist_ok=True)
    tmp = FILE_IMPOSTAZIONI + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(imp, f, ensure_ascii=False, indent=2)
    os.replace(tmp, FILE_IMPOSTAZIONI)


CAMPI_REGISTRO = ["quando", "tipo", "chiave", "numero", "cliente", "telefono", "pdf"]


def leggi_registro():
    """{chiave: ultima apertura}  (chiave = 'tipo:DocEntry' oppure 'sollecito:CardCode')."""
    ultimi = {}
    try:
        with open(FILE_REGISTRO, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f, delimiter=";"):
                ultimi[r.get("chiave", "")] = r.get("quando", "")
    except OSError:
        pass
    return ultimi


def scrivi_registro(tipo, chiave, numero, cliente, telefono, pdf):
    os.makedirs(EXPORT_DIR, exist_ok=True)
    nuovo = not os.path.exists(FILE_REGISTRO)
    with open(FILE_REGISTRO, "a", encoding="utf-8-sig" if nuovo else "utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CAMPI_REGISTRO, delimiter=";")
        if nuovo:
            w.writeheader()
        w.writerow({"quando": datetime.now().strftime("%d/%m/%Y %H:%M"), "tipo": tipo, "chiave": chiave, "numero": numero,
                    "cliente": cliente, "telefono": telefono, "pdf": os.path.basename(pdf or "")})


# --------------------------------------------------------------------------
# Lettura da SAP (SQL, sola lettura)
# --------------------------------------------------------------------------
def _righe(conn, sql, params=()):
    """Una query su un cursore nuovo, letta tutta subito (con python-tds non si riusano i cursori)."""
    cur = conn.cursor()
    cur.execute(sql, tuple(params))
    return cur.fetchall()


def _t(v):
    return (str(v).strip() if v is not None else "")


def nome_azienda(conn):
    r = _righe(conn, "SELECT CompnyName FROM OADM")
    return _t(r[0][0]) if r else ""


def _telefoni(*valori):
    """Numeri distinti, nell'ordine di preferenza (cellulare del contatto, cellulare del cliente, telefoni)."""
    visti = []
    for v in valori:
        v = _t(v)
        if v and v not in visti:
            visti.append(v)
    return visti


def cerca_documenti(conn, tipo, dal, al, testo="", massimo=400):
    testata = DOCUMENTI[tipo][0]
    testo = (testo or "").strip()
    sql = f"""
        SELECT TOP {int(massimo)} D.DocEntry, D.DocNum, D.DocDate, D.DocDueDate, D.CardCode, D.CardName,
               D.DocTotal, D.DocTotalFC, D.DocCur, D.NumAtCard, D.DocStatus,
               P.Cellolar, P.Name, C.Cellular, C.Phone1, C.Phone2
        FROM {testata} D
        LEFT JOIN OCRD C ON C.CardCode = D.CardCode
        LEFT JOIN OCPR P ON P.CntctCode = D.CntctCode
        WHERE D.CANCELED = 'N' AND D.DocDate >= ? AND D.DocDate <= ?
          AND (? = '' OR D.CardCode LIKE ? OR D.CardName LIKE ? OR D.NumAtCard LIKE ? OR CAST(D.DocNum AS NVARCHAR(20)) = ?)
        ORDER BY D.DocDate DESC, D.DocNum DESC"""
    simile = f"%{testo}%"
    out = []
    for r in _righe(conn, sql, (dal, al, testo, simile, simile, simile, testo)):
        valuta = _t(r[8])
        locale = not valuta or valuta.upper() in ("EUR", "€")
        out.append({"tipo": tipo, "docentry": r[0], "numero": r[1], "data": r[2], "scadenza": r[3], "cardcode": _t(r[4]),
                    "cliente": _t(r[5]), "totale": r[6] if locale else r[7], "valuta": "EUR" if locale else valuta,
                    "rif": _t(r[9]), "aperto": _t(r[10]) == "O", "contatto": _t(r[12]),
                    "telefoni": _telefoni(r[11], r[13], r[14], r[15])})
    return out


def fatture_scadute(conn, al_giorno=None):
    """Clienti con fatture aperte scadute: [{cardcode, cliente, telefoni, fatture:[...], totale, giorni}]."""
    al_giorno = al_giorno or date.today()
    sql = """
        SELECT D.DocEntry, D.DocNum, D.DocDate, D.DocDueDate, D.DocTotal, D.PaidToDate, D.CardCode, D.CardName,
               C.Cellular, C.Phone1, C.Phone2, P.Cellolar, P.Name
        FROM OINV D
        INNER JOIN OCRD C ON C.CardCode = D.CardCode
        LEFT JOIN OCPR P ON P.CardCode = C.CardCode AND P.Name = C.CntctPrsn
        WHERE D.CANCELED = 'N' AND D.DocStatus = 'O' AND D.DocDueDate < ?
          AND D.DocTotal - D.PaidToDate > 0.01
        ORDER BY D.CardName, D.DocDueDate"""
    clienti = {}
    for r in _righe(conn, sql, (al_giorno,)):
        c = clienti.setdefault(_t(r[6]), {"cardcode": _t(r[6]), "cliente": _t(r[7]), "contatto": _t(r[12]),
                                          "telefoni": _telefoni(r[11], r[8], r[9], r[10]), "fatture": []})
        residuo = Decimal(str(r[4] or 0)) - Decimal(str(r[5] or 0))
        scad = r[3].date() if isinstance(r[3], datetime) else r[3]
        c["fatture"].append({"docentry": r[0], "numero": r[1], "data": r[2], "scadenza": r[3], "residuo": residuo,
                             "giorni": (al_giorno - scad).days if scad else 0})
    for c in clienti.values():
        c["totale"] = sum((f["residuo"] for f in c["fatture"]), Decimal(0))
        c["giorni"] = max(f["giorni"] for f in c["fatture"])
    return sorted(clienti.values(), key=lambda c: (-c["giorni"], c["cliente"]))


def ordini_pronti(conn):
    """Ordini cliente aperti con la disponibilita' in magazzino delle righe ancora da evadere.
    La giacenza e' quella attuale del magazzino della riga, senza riservarla tra un ordine e l'altro."""
    sql = """
        SELECT D.DocEntry, D.DocNum, D.DocDate, D.DocDueDate, D.CardCode, D.CardName, D.NumAtCard,
               P.Cellolar, P.Name, C.Cellular, C.Phone1, C.Phone2,
               R.ItemCode, R.Dscription, R.OpenInvQty, ISNULL(W.OnHand, 0), I.InvntryUom
        FROM ORDR D
        INNER JOIN RDR1 R ON R.DocEntry = D.DocEntry
        INNER JOIN OITM I ON I.ItemCode = R.ItemCode AND I.InvntItem = 'Y'
        LEFT JOIN OITW W ON W.ItemCode = R.ItemCode AND W.WhsCode = R.WhsCode
        LEFT JOIN OCRD C ON C.CardCode = D.CardCode
        LEFT JOIN OCPR P ON P.CntctCode = D.CntctCode
        WHERE D.DocStatus = 'O' AND D.CANCELED = 'N' AND R.LineStatus = 'O' AND R.OpenInvQty > 0
        ORDER BY D.DocDueDate, D.DocNum, R.LineNum"""
    ordini = {}
    for r in _righe(conn, sql):
        o = ordini.setdefault(r[0], {"tipo": "ordine", "docentry": r[0], "numero": r[1], "data": r[2], "consegna": r[3],
                                     "cardcode": _t(r[4]), "cliente": _t(r[5]), "rif": _t(r[6]), "contatto": _t(r[8]),
                                     "telefoni": _telefoni(r[7], r[9], r[10], r[11]), "righe": []})
        da_evadere = Decimal(str(r[14] or 0))
        giacenza = Decimal(str(r[15] or 0))
        o["righe"].append({"codice": _t(r[12]), "descrizione": _t(r[13]), "qta": da_evadere, "giacenza": giacenza,
                           "um": _t(r[16]), "pronta": giacenza >= da_evadere})
    for o in ordini.values():
        pronte = sum(1 for x in o["righe"] if x["pronta"])
        o["pronte"] = pronte
        o["stato"] = "pronto" if pronte == len(o["righe"]) else "parziale" if pronte else "attesa"
    return list(ordini.values())


# --------------------------------------------------------------------------
# PDF dei documenti
# --------------------------------------------------------------------------
class IndicePdf:
    """I PDF della cartella (e sottocartelle), per trovare quello di un documento dal suo numero."""

    def __init__(self):
        self.file = []      # [(percorso, nome minuscolo, set di numeri nel nome, data modifica)]
        self.cartella = None
        self.troppi = False

    def aggiorna(self, cartella, sottocartelle=True):
        self.file, self.cartella, self.troppi = [], cartella, False
        if not cartella or not os.path.isdir(cartella):
            return
        for radice, cartelle, nomi in os.walk(cartella):
            for n in nomi:
                if n.lower().endswith(ESTENSIONI) and not n.startswith("~$"):     # ~$ = file temporanei di Word
                    p = os.path.join(radice, n)
                    try:
                        mt = os.path.getmtime(p)
                    except OSError:
                        continue
                    self.file.append((p, n.lower(), set(re.findall(r"\d+", n)), mt))
                    if len(self.file) >= MAX_FILE_INDICE:
                        self.troppi = True
                        return
            if not sottocartelle:
                break

    def trova(self, doc):
        """Il PDF piu' probabile per il documento, oppure None.
        Il nome deve contenere il numero del documento (come numero a se', non dentro un altro numero)."""
        numero = str(doc["numero"])
        parole = DOCUMENTI[doc["tipo"]][3]
        altre = [p for t, v in DOCUMENTI.items() if t != doc["tipo"] for p in v[3]]
        cliente = (doc.get("cardcode") or "").lower()
        migliore = None
        for p, nome, numeri, mt in self.file:
            if numero not in numeri:
                continue
            punti = 0
            if any(w in nome for w in parole):
                punti += 4
            elif any(w in nome for w in altre):
                punti -= 6          # e' il PDF di un altro tipo di documento con lo stesso numero
            if cliente and cliente in nome:
                punti += 2
            anno = getattr(doc.get("data"), "year", None)
            if anno and str(anno) in numeri:
                punti += 1
            chiave = (punti, p.lower().endswith(".pdf"), mt)      # a parita', meglio il PDF del Word
            if migliore is None or chiave > migliore[0]:
                migliore = (chiave, p)
        if migliore and migliore[0][0] >= -1:
            return migliore[1]
        return None


# --------------------------------------------------------------------------
# Messaggi
# --------------------------------------------------------------------------
def valori_documento(doc, azienda):
    return {"cliente": doc.get("cliente", ""), "contatto": doc.get("contatto") or doc.get("cliente", ""),
            "numero": doc.get("numero", ""), "data": gg(doc.get("data")),
            "totale": euro(doc.get("totale"), doc.get("valuta", "EUR")) if doc.get("totale") is not None else "",
            "rif": f" (vostro riferimento {doc['rif']})" if doc.get("rif") else "",
            "scadenza": gg(doc.get("scadenza")), "azienda": azienda, "elenco": ""}


def testo_documento(doc, imp):
    return compila(imp["modelli"][doc["tipo"]], valori_documento(doc, imp.get("azienda", "")))


def testo_sollecito(cliente, imp):
    elenco = "\n".join(f"- Fattura n. {f['numero']} del {gg(f['data'])}, scaduta il {gg(f['scadenza'])}: {euro(f['residuo'])}"
                       for f in cliente["fatture"])
    v = {"cliente": cliente["cliente"], "contatto": cliente.get("contatto") or cliente["cliente"], "numero": "", "data": "",
         "totale": euro(cliente["totale"]), "rif": "", "scadenza": "", "azienda": imp.get("azienda", ""), "elenco": elenco}
    return compila(imp["modelli"]["sollecito"], v)


def testo_pronto(ordine, imp):
    v = valori_documento(ordine, imp.get("azienda", ""))
    righe = [x for x in ordine["righe"] if x["pronta"]] if ordine["stato"] == "parziale" else ordine["righe"]
    v["elenco"] = "\n".join(f"- {x['descrizione']} ({x['codice']}): {quantita(x['qta'])} {x['um']}".rstrip() for x in righe)
    modello = imp["modelli"]["parziale" if ordine["stato"] == "parziale" else "pronto"]
    return compila(modello, v)


# --------------------------------------------------------------------------
# WhatsApp e appunti (Windows)
# --------------------------------------------------------------------------
def indirizzo_chat(numero, testo, modo="desktop"):
    t = quote(testo or "", safe="")
    if modo == "web":
        return f"https://web.whatsapp.com/send?phone={numero}&text={t}"
    return f"whatsapp://send?phone={numero}&text={t}"


def whatsapp_desktop_installato():
    """True se in Windows c'e' un'app registrata per i collegamenti "whatsapp:" (WhatsApp per Windows).
    Senza, Windows mostrerebbe "Serve una nuova app per aprire questo collegamento"."""
    try:
        import ctypes
        from ctypes import wintypes
        funz = ctypes.windll.shlwapi.AssocQueryStringW
        funz.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                         wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        ASSOCF_IS_PROTOCOL = 0x00001000
        for cosa in (4, 2, 3):          # nome dell'app, programma, comando
            dim = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if funz(ASSOCF_IS_PROTOCOL, cosa, "whatsapp", "open", buf, ctypes.byref(dim)) == 0 and buf.value.strip():
                return True
        return False
    except Exception:
        return False


def apri_chat(numero, testo, modo="desktop"):
    """Apre la chat. Ritorna il modo usato davvero ('desktop' o 'web')."""
    if modo == "desktop" and whatsapp_desktop_installato():
        try:
            os.startfile(indirizzo_chat(numero, testo, "desktop"))      # app WhatsApp per Windows
            return "desktop"
        except (OSError, AttributeError):
            pass
    webbrowser.open(indirizzo_chat(numero, testo, "web"))               # app non installata: WhatsApp Web
    return "web"


def copia_file_negli_appunti(percorso):
    """Mette il file negli appunti come se fosse stato copiato da Esplora risorse (si incolla con Ctrl+V)."""
    import win32clipboard
    percorso = os.path.abspath(percorso)
    dropfiles = struct.pack("IiiII", 20, 0, 0, 0, 1)            # DROPFILES: offset elenco, punto, fNC, fWide (Unicode)
    dati = dropfiles + (percorso + "\0\0").encode("utf-16-le")
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32clipboard.CF_HDROP, dati)
        effetto = win32clipboard.RegisterClipboardFormat("Preferred DropEffect")
        win32clipboard.SetClipboardData(effetto, struct.pack("I", 1))   # 1 = copia
    finally:
        win32clipboard.CloseClipboard()


def _trova_libreoffice():
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        p = os.path.join(base, "LibreOffice", "program", "soffice.exe")
        if os.path.isfile(p):
            return p
    return None


def in_pdf(percorso):
    """Il PDF da allegare: il file stesso se e' un PDF, altrimenti il documento Word convertito in PDF
    (in export/pdf_convertiti, rifatto solo se il Word e' stato modificato). Usa Word, oppure LibreOffice."""
    if percorso.lower().endswith(".pdf"):
        return percorso
    os.makedirs(DIR_CONVERTITI, exist_ok=True)
    dest = os.path.join(DIR_CONVERTITI, os.path.splitext(os.path.basename(percorso))[0] + ".pdf")
    if os.path.isfile(dest) and os.path.getmtime(dest) >= os.path.getmtime(percorso):
        return dest
    errori = []
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        word = win32com.client.DispatchEx("Word.Application")     # un Word a parte: non tocca quello eventualmente aperto
        try:
            word.Visible = False
            word.DisplayAlerts = 0
            doc = word.Documents.Open(os.path.abspath(percorso), ConfirmConversions=False, ReadOnly=True, AddToRecentFiles=False)
            try:
                doc.ExportAsFixedFormat(os.path.abspath(dest), 17)    # 17 = PDF
            finally:
                doc.Close(False)
        finally:
            word.Quit()
    except Exception as e:
        errori.append(f"Word: {e}")
    if not os.path.isfile(dest) or os.path.getmtime(dest) < os.path.getmtime(percorso):
        soffice = _trova_libreoffice()
        if soffice:
            try:
                subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", DIR_CONVERTITI, os.path.abspath(percorso)],
                               timeout=180, capture_output=True)
            except Exception as e:
                errori.append(f"LibreOffice: {e}")
    if os.path.isfile(dest) and os.path.getmtime(dest) >= os.path.getmtime(percorso):
        return dest
    raise ErroreSAP("Non riesco a trasformare il documento Word in PDF:\n" + os.path.basename(percorso) +
                    "\n\nServe Microsoft Word (o LibreOffice) installato su questo PC. In alternativa esporta il documento da SAP in PDF."
                    + ("\n\nDettagli: " + "; ".join(errori) if errori else ""))


def mostra_in_cartella(percorso):
    try:
        subprocess.Popen(["explorer", "/select,", os.path.abspath(percorso)])
    except OSError:
        pass


def apri_file(percorso):
    try:
        os.startfile(percorso)
    except (OSError, AttributeError):
        webbrowser.open("file:///" + os.path.abspath(percorso).replace("\\", "/"))


# --------------------------------------------------------------------------
# Finestra
# --------------------------------------------------------------------------
def _collega():
    """Usa config.ini e il collegamento del programma Etichette SAP (sap_clabel.py)."""
    try:
        import sap_clabel
    except ImportError:
        raise ErroreSAP("Non trovo sap_clabel.py: copia whatsapp_sap.py nella cartella del programma Etichette SAP.")
    try:
        cfg = sap_clabel.carica_config()
        return sap_clabel.connetti(cfg)
    except SystemExit as e:
        raise ErroreSAP(str(e) or "Collegamento a SAP non riuscito.")
    except Exception as e:
        raise ErroreSAP(f"Collegamento a SAP non riuscito:\n{e}")


def main(collega_sap=None):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    collega_sap = collega_sap or _collega
    st = {"conn": None, "imp": impostazioni(), "registro": leggi_registro(), "indice": IndicePdf(),
          "docs": [], "solleciti": [], "ordini": [], "sel": None, "pdf": None}

    def conn():
        if st["conn"] is None:
            st["conn"] = collega_sap()
            if not st["imp"].get("azienda"):
                try:
                    st["imp"]["azienda"] = nome_azienda(st["conn"])
                    v_azienda.set(st["imp"]["azienda"])
                except Exception:
                    pass
        return st["conn"]

    def fai(azione):
        def esegui(*_):
            fin.config(cursor="watch"); fin.update_idletasks()
            try:
                azione()
            except ErroreSAP as e:
                messagebox.showerror(TITOLO, str(e))
            except Exception as e:
                st["conn"] = None
                messagebox.showerror(TITOLO, f"Errore imprevisto:\n{type(e).__name__}: {e}")
            finally:
                fin.config(cursor="")
        return esegui

    fin = tk.Tk()
    fin.title(TITOLO)
    fin.geometry("1150x780")
    fin.minsize(900, 620)
    try:
        ttk.Style().theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    stile = ttk.Style()
    stile.configure("Grande.TButton", font=("Segoe UI", 11, "bold"), padding=(14, 8))
    stile.configure("Treeview", rowheight=24)

    alto = ttk.PanedWindow(fin, orient="vertical")
    alto.pack(fill="both", expand=True, padx=8, pady=8)
    nb = ttk.Notebook(alto)
    alto.add(nb, weight=3)

    def tabella(padre, colonne):
        cornice = ttk.Frame(padre)
        tv = ttk.Treeview(cornice, columns=[c[0] for c in colonne], show="headings", selectmode="browse")
        for nome, titolo, larg, anc in colonne:
            tv.heading(nome, text=titolo)
            tv.column(nome, width=larg, anchor=anc, stretch=nome in ("cliente", "descrizione"))
        sb = ttk.Scrollbar(cornice, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        tv.tag_configure("inviato", foreground="#2b7a3d")
        tv.tag_configure("attesa", foreground="#8a8a8a")
        tv.tag_configure("pronto", foreground="#1b5e20")
        return cornice, tv

    # ---------------------------------------------------------- scheda Documenti
    t_doc = ttk.Frame(nb, padding=8)
    nb.add(t_doc, text="  Documenti  ")
    barra = ttk.Frame(t_doc)
    barra.pack(fill="x")
    v_tipo = tk.StringVar(value=DOCUMENTI["offerta"][2])
    ttk.Label(barra, text="Documento").pack(side="left")
    cb_tipo = ttk.Combobox(barra, textvariable=v_tipo, state="readonly", width=18, values=[v[2] for v in DOCUMENTI.values()])
    cb_tipo.pack(side="left", padx=(4, 12))
    v_dal = tk.StringVar(value=gg(date.today() - timedelta(days=30)))
    v_al = tk.StringVar(value=gg(date.today()))
    ttk.Label(barra, text="Dal").pack(side="left")
    ttk.Entry(barra, textvariable=v_dal, width=11).pack(side="left", padx=(4, 8))
    ttk.Label(barra, text="al").pack(side="left")
    ttk.Entry(barra, textvariable=v_al, width=11).pack(side="left", padx=(4, 12))
    ttk.Label(barra, text="Cliente, numero o rif.").pack(side="left")
    v_cerca = tk.StringVar()
    e_cerca = ttk.Entry(barra, textvariable=v_cerca, width=24)
    e_cerca.pack(side="left", padx=(4, 8))
    b_cerca = ttk.Button(barra, text="Cerca")
    b_cerca.pack(side="left")
    v_info_doc = tk.StringVar()
    ttk.Label(t_doc, textvariable=v_info_doc, foreground="#555", wraplength=1050, justify="left").pack(fill="x", pady=(6, 4))
    cor, tv_doc = tabella(t_doc, [("numero", "Numero", 80, "e"), ("data", "Data", 90, "center"), ("cliente", "Cliente", 300, "w"),
                                  ("totale", "Totale", 110, "e"), ("rif", "Rif. cliente", 130, "w"), ("telefono", "Cellulare", 130, "w"),
                                  ("pdf", "File", 60, "center"), ("inviato", "Aperto in WhatsApp", 140, "center")])
    cor.pack(fill="both", expand=True)

    def tipo_scelto():
        return next(k for k, v in DOCUMENTI.items() if v[2] == v_tipo.get())

    def cerca_doc():
        dal, al = leggi_data(v_dal.get()), leggi_data(v_al.get())
        if al < dal:
            raise ErroreSAP("La data finale e' prima di quella iniziale.")
        st["indice"].aggiorna(st["imp"]["cartella_pdf"], st["imp"]["sottocartelle"])
        st["docs"] = cerca_documenti(conn(), tipo_scelto(), dal, al, v_cerca.get())
        for d in st["docs"]:
            d["pdf"] = st["indice"].trova(d)
        mostra_doc()

    def mostra_doc():
        tv_doc.delete(*tv_doc.get_children())
        for i, d in enumerate(st["docs"]):
            quando = st["registro"].get(f"{d['tipo']}:{d['docentry']}", "")
            tv_doc.insert("", "end", iid=str(i), tags=("inviato",) if quando else (),
                          values=(d["numero"], gg(d["data"]), d["cliente"], euro(d["totale"], d["valuta"]), d["rif"],
                                  d["telefoni"][0] if d["telefoni"] else "-", ("PDF" if d["pdf"].lower().endswith(".pdf") else "Word") if d["pdf"] else "no", quando))
        con_pdf = sum(1 for d in st["docs"] if d["pdf"])
        nota = ""
        if not os.path.isdir(st["imp"]["cartella_pdf"]):
            nota = "  ·  Cartella dei PDF non trovata: impostala nella scheda Impostazioni."
        elif st["indice"].troppi:
            nota = f"  ·  Nella cartella ci sono piu' di {MAX_FILE_INDICE} PDF: ne ho letti solo una parte."
        v_info_doc.set(f"{len(st['docs'])} documenti, {con_pdf} con il file trovato (PDF o Word)." + nota +
                       ("" if len(st["docs"]) < 400 else "  ·  Mostrati i primi 400: restringi la ricerca."))

    b_cerca.config(command=fai(cerca_doc))
    e_cerca.bind("<Return>", fai(cerca_doc))
    cb_tipo.bind("<<ComboboxSelected>>", fai(cerca_doc))
    tv_doc.bind("<<TreeviewSelect>>", lambda e: scegli("doc"))

    # ---------------------------------------------------------- scheda Solleciti
    t_sol = ttk.Frame(nb, padding=8)
    nb.add(t_sol, text="  Solleciti  ")
    barra = ttk.Frame(t_sol)
    barra.pack(fill="x")
    ttk.Label(barra, text="Fatture scadute e non pagate").pack(side="left")
    v_min_giorni = tk.StringVar(value="0")
    ttk.Label(barra, text="   scadute da almeno").pack(side="left")
    ttk.Spinbox(barra, from_=0, to=365, textvariable=v_min_giorni, width=5).pack(side="left", padx=4)
    ttk.Label(barra, text="giorni").pack(side="left")
    b_sol = ttk.Button(barra, text="Aggiorna")
    b_sol.pack(side="left", padx=10)
    v_info_sol = tk.StringVar()
    ttk.Label(t_sol, textvariable=v_info_sol, foreground="#555", wraplength=1050, justify="left").pack(fill="x", pady=(6, 4))
    cor, tv_sol = tabella(t_sol, [("cliente", "Cliente", 340, "w"), ("fatture", "Fatture", 70, "e"), ("totale", "Da saldare", 120, "e"),
                                  ("giorni", "Ritardo max (gg)", 120, "e"), ("telefono", "Cellulare", 130, "w"),
                                  ("inviato", "Ultimo sollecito", 140, "center")])
    cor.pack(fill="both", expand=True)

    def carica_sol():
        try:
            minimo = max(0, int(v_min_giorni.get() or 0))
        except ValueError:
            raise ErroreSAP("I giorni devono essere un numero.")
        tutti = fatture_scadute(conn())
        st["solleciti"] = []
        for c in tutti:
            fatture = [f for f in c["fatture"] if f["giorni"] >= minimo]
            if fatture:
                c = dict(c, fatture=fatture)
                c["totale"] = sum((f["residuo"] for f in fatture), Decimal(0))
                c["giorni"] = max(f["giorni"] for f in fatture)
                st["solleciti"].append(c)
        tv_sol.delete(*tv_sol.get_children())
        for i, c in enumerate(st["solleciti"]):
            quando = st["registro"].get(f"sollecito:{c['cardcode']}", "")
            tv_sol.insert("", "end", iid=str(i), tags=("inviato",) if quando else (),
                          values=(c["cliente"], len(c["fatture"]), euro(c["totale"]), c["giorni"],
                                  c["telefoni"][0] if c["telefoni"] else "-", quando))
        totale = sum((c["totale"] for c in st["solleciti"]), Decimal(0))
        v_info_sol.set(f"{len(st['solleciti'])} clienti con fatture scadute, totale {euro(totale)}. "
                       "Importi residui delle fatture aperte; acconti e note di credito non abbinate non sono sottratti.")

    b_sol.config(command=fai(carica_sol))
    tv_sol.bind("<<TreeviewSelect>>", lambda e: scegli("sol"))

    # ---------------------------------------------------------- scheda Merce pronta
    t_pr = ttk.Frame(nb, padding=8)
    nb.add(t_pr, text="  Merce pronta  ")
    barra = ttk.Frame(t_pr)
    barra.pack(fill="x")
    ttk.Label(barra, text="Ordini cliente aperti").pack(side="left")
    v_filtro = tk.StringVar(value="Pronti e parziali")
    cb_filtro = ttk.Combobox(barra, textvariable=v_filtro, state="readonly", width=18,
                             values=["Pronti e parziali", "Solo pronti", "Tutti gli ordini aperti"])
    cb_filtro.pack(side="left", padx=8)
    b_pr = ttk.Button(barra, text="Aggiorna")
    b_pr.pack(side="left")
    v_info_pr = tk.StringVar()
    ttk.Label(t_pr, textvariable=v_info_pr, foreground="#555", wraplength=1050, justify="left").pack(fill="x", pady=(6, 4))
    pan = ttk.PanedWindow(t_pr, orient="vertical")
    pan.pack(fill="both", expand=True)
    cor, tv_pr = tabella(pan, [("numero", "Ordine", 80, "e"), ("data", "Data", 90, "center"), ("cliente", "Cliente", 300, "w"),
                               ("consegna", "Consegna", 90, "center"), ("stato", "Merce", 140, "w"),
                               ("telefono", "Cellulare", 130, "w"), ("inviato", "Avvisato", 140, "center")])
    pan.add(cor, weight=3)
    cor2, tv_righe = tabella(pan, [("codice", "Articolo", 140, "w"), ("descrizione", "Descrizione", 360, "w"),
                                   ("qta", "Da evadere", 90, "e"), ("giacenza", "In magazzino", 100, "e"), ("um", "UM", 60, "center"),
                                   ("ok", "", 80, "center")])
    pan.add(cor2, weight=2)

    def carica_pr():
        tutti = ordini_pronti(conn())
        f = v_filtro.get()
        st["ordini"] = [o for o in tutti if f == "Tutti gli ordini aperti" or o["stato"] == "pronto"
                        or (f == "Pronti e parziali" and o["stato"] == "parziale")]
        st["ordini"].sort(key=lambda o: ({"pronto": 0, "parziale": 1}.get(o["stato"], 2), o["consegna"] or date.max, o["numero"]))
        tv_pr.delete(*tv_pr.get_children())
        tv_righe.delete(*tv_righe.get_children())
        for i, o in enumerate(st["ordini"]):
            quando = st["registro"].get(f"pronto:{o['docentry']}", "")
            stato = {"pronto": "Tutta disponibile", "parziale": f"Parziale ({o['pronte']} di {len(o['righe'])} righe)"}.get(o["stato"], "Non disponibile")
            tv_pr.insert("", "end", iid=str(i), tags=("inviato",) if quando else (o["stato"],),
                         values=(o["numero"], gg(o["data"]), o["cliente"], gg(o["consegna"]), stato,
                                 o["telefoni"][0] if o["telefoni"] else "-", quando))
        np = sum(1 for o in tutti if o["stato"] == "pronto")
        npar = sum(1 for o in tutti if o["stato"] == "parziale")
        v_info_pr.set(f"{len(tutti)} ordini aperti: {np} con la merce tutta disponibile, {npar} in parte. "
                      "La giacenza è quella attuale e non è riservata: se due ordini chiedono lo stesso articolo, controlla prima di avvisare.")

    b_pr.config(command=fai(carica_pr))
    cb_filtro.bind("<<ComboboxSelected>>", fai(carica_pr))
    tv_pr.bind("<<TreeviewSelect>>", lambda e: scegli("pr"))

    # ---------------------------------------------------------- scheda Impostazioni
    t_imp = ttk.Frame(nb, padding=10)
    nb.add(t_imp, text="  Impostazioni  ")
    imp = st["imp"]
    v_azienda = tk.StringVar(value=imp["azienda"])
    v_cart = tk.StringVar(value=imp["cartella_pdf"])
    v_sotto = tk.BooleanVar(value=imp["sottocartelle"])
    v_pref = tk.StringVar(value=imp["prefisso"])
    v_modo = tk.StringVar(value=imp["modo"])
    g = ttk.Frame(t_imp)
    g.pack(fill="x")
    g.columnconfigure(1, weight=1)
    ttk.Label(g, text="Firma ({azienda})").grid(row=0, column=0, sticky="w", pady=3)
    ttk.Entry(g, textvariable=v_azienda).grid(row=0, column=1, columnspan=2, sticky="ew", pady=3)
    ttk.Label(g, text="Cartella dei PDF di SAP").grid(row=1, column=0, sticky="w", pady=3)
    ttk.Entry(g, textvariable=v_cart).grid(row=1, column=1, sticky="ew", pady=3)

    def sfoglia():
        c = filedialog.askdirectory(title="Cartella dove SAP salva i PDF dei documenti", initialdir=v_cart.get() or SCRIPT_DIR)
        if c:
            v_cart.set(os.path.normpath(c))

    ttk.Button(g, text="Sfoglia…", command=sfoglia).grid(row=1, column=2, padx=(6, 0))
    ttk.Checkbutton(g, text="Cerca anche nelle sottocartelle", variable=v_sotto).grid(row=2, column=1, sticky="w")
    ttk.Label(g, text="Prefisso internazionale").grid(row=3, column=0, sticky="w", pady=3)
    ttk.Entry(g, textvariable=v_pref, width=6).grid(row=3, column=1, sticky="w", pady=3)
    ttk.Label(g, text="Apri le chat con").grid(row=4, column=0, sticky="w", pady=3)
    mf = ttk.Frame(g)
    mf.grid(row=4, column=1, sticky="w")
    ttk.Radiobutton(mf, text="WhatsApp per Windows (consigliato: il PDF si incolla con Ctrl+V)", value="desktop", variable=v_modo).pack(anchor="w")
    ttk.Radiobutton(mf, text="WhatsApp Web nel browser (il PDF va trascinato nella chat)", value="web", variable=v_modo).pack(anchor="w")
    ttk.Label(t_imp, text="Testi dei messaggi").pack(anchor="w", pady=(12, 2))
    mm = ttk.Frame(t_imp)
    mm.pack(fill="both", expand=True)
    v_mod = tk.StringVar(value=NOMI_MODELLI["offerta"])
    cb_mod = ttk.Combobox(mm, textvariable=v_mod, state="readonly", width=32, values=list(NOMI_MODELLI.values()))
    cb_mod.pack(anchor="w")
    tx_mod = tk.Text(mm, height=8, wrap="word", font=("Segoe UI", 10), undo=True)
    tx_mod.pack(fill="both", expand=True, pady=4)
    ttk.Label(mm, text="Campi che puoi usare: " + SEGNAPOSTO + "   ({elenco} = fatture del sollecito o articoli pronti)",
              foreground="#555", wraplength=1000).pack(anchor="w")
    modelli_in_modifica = dict(imp["modelli"])
    mod_corrente = ["offerta"]

    def chiave_modello():
        return next(k for k, v in NOMI_MODELLI.items() if v == v_mod.get())

    def mostra_modello(_=None):
        modelli_in_modifica[mod_corrente[0]] = tx_mod.get("1.0", "end").strip()
        mod_corrente[0] = chiave_modello()
        tx_mod.delete("1.0", "end")
        tx_mod.insert("1.0", modelli_in_modifica[mod_corrente[0]])

    cb_mod.bind("<<ComboboxSelected>>", mostra_modello)
    tx_mod.insert("1.0", modelli_in_modifica["offerta"])
    pb = ttk.Frame(t_imp)
    pb.pack(fill="x", pady=(6, 0))

    def ripristina():
        if messagebox.askyesno(TITOLO, f"Rimetto il testo originale per \"{v_mod.get()}\"?"):
            tx_mod.delete("1.0", "end")
            tx_mod.insert("1.0", MODELLI[mod_corrente[0]])

    def salva_imp():
        modelli_in_modifica[mod_corrente[0]] = tx_mod.get("1.0", "end").strip() or MODELLI[mod_corrente[0]]
        pref = re.sub(r"\D", "", v_pref.get())
        if not pref:
            raise ErroreSAP("Scrivi il prefisso internazionale (per l'Italia 39).")
        imp.update(azienda=v_azienda.get().strip(), cartella_pdf=v_cart.get().strip(), sottocartelle=bool(v_sotto.get()),
                   prefisso=pref, modo=v_modo.get(), modelli=dict(modelli_in_modifica))
        v_pref.set(pref)
        salva_impostazioni(imp)
        nota = "" if os.path.isdir(imp["cartella_pdf"]) else "\n\nAttenzione: la cartella dei PDF non esiste."
        messagebox.showinfo(TITOLO, "Impostazioni salvate." + nota)
        if st["sel"]:
            scegli(st["sel"][0])

    ttk.Button(pb, text="Ripristina il testo originale", command=ripristina).pack(side="left")
    ttk.Button(pb, text="Salva impostazioni", command=fai(salva_imp)).pack(side="right")

    # ---------------------------------------------------------- pannello messaggio (comune)
    msg = ttk.LabelFrame(alto, text=" Messaggio WhatsApp ", padding=8)
    alto.add(msg, weight=2)
    riga = ttk.Frame(msg)
    riga.pack(fill="x")
    v_dest = tk.StringVar(value="Scegli un documento, un cliente da sollecitare o un ordine pronto.")
    ttk.Label(riga, textvariable=v_dest, font=("Segoe UI", 10, "bold")).pack(side="left")
    riga2 = ttk.Frame(msg)
    riga2.pack(fill="x", pady=4)
    ttk.Label(riga2, text="Cellulare").pack(side="left")
    v_tel = tk.StringVar()
    cb_tel = ttk.Combobox(riga2, textvariable=v_tel, width=22)
    cb_tel.pack(side="left", padx=(4, 6))
    v_tel_info = tk.StringVar()
    l_tel_info = ttk.Label(riga2, textvariable=v_tel_info, foreground="#555")
    l_tel_info.pack(side="left")
    v_pdf = tk.StringVar(value="")
    ttk.Label(riga2, textvariable=v_pdf).pack(side="left", padx=(16, 6))
    b_pdf_apri = ttk.Button(riga2, text="Apri file")
    b_pdf_scegli = ttk.Button(riga2, text="Scegli file…")
    b_pdf_togli = ttk.Button(riga2, text="Senza PDF")
    for b in (b_pdf_apri, b_pdf_scegli, b_pdf_togli):
        b.pack(side="left", padx=2)
    riga3 = ttk.Frame(msg)
    riga3.pack(side="bottom", fill="x")          # prima del testo: il pulsante resta sempre visibile
    tx_msg = tk.Text(msg, height=6, wrap="word", font=("Segoe UI", 10), undo=True)
    tx_msg.pack(fill="both", expand=True, pady=4)
    b_invia = ttk.Button(riga3, text="Apri in WhatsApp", style="Grande.TButton", state="disabled")
    b_invia.pack(side="right")
    v_stato = tk.StringVar()
    ttk.Label(riga3, textvariable=v_stato, foreground="#2b7a3d", wraplength=760, justify="left").pack(side="left", fill="x", expand=True)

    def aggiorna_pdf():
        tipo = st["sel"][0] if st["sel"] else ""
        if tipo != "doc":
            v_pdf.set("")
            for b in (b_pdf_apri, b_pdf_scegli, b_pdf_togli):
                b.pack_forget()
        else:
            for b in (b_pdf_apri, b_pdf_scegli, b_pdf_togli):
                b.pack(side="left", padx=2)
            if not st["pdf"]:
                v_pdf.set("Allegato: non trovato (solo testo)")
            elif st["pdf"].lower().endswith(".pdf"):
                v_pdf.set(f"PDF: {os.path.basename(st['pdf'])}")
            else:
                v_pdf.set(f"Word: {os.path.basename(st['pdf'])} (diventa PDF all'invio)")
            b_pdf_apri.config(state="normal" if st["pdf"] else "disabled")
            b_pdf_togli.config(state="normal" if st["pdf"] else "disabled")
        b_invia.config(text="Apri in WhatsApp con il PDF" if st["pdf"] else "Apri in WhatsApp")

    def controlla_tel(*_):
        n = numero_whatsapp(v_tel.get(), st["imp"]["prefisso"])
        l_tel_info.config(foreground="#555" if n and not sembra_fisso(n, st["imp"]["prefisso"]) else "#b26a00")
        if not v_tel.get().strip():
            v_tel_info.set("Manca il numero: scrivilo qui")
        elif not n:
            v_tel_info.set("Numero non valido")
        elif sembra_fisso(n, st["imp"]["prefisso"]):
            v_tel_info.set(f"+{n}: sembra un fisso, su WhatsApp potrebbe non esserci")
        else:
            v_tel_info.set(f"+{n}")
        b_invia.config(state="normal" if (n and st["sel"]) else "disabled")

    v_tel.trace_add("write", controlla_tel)

    def scegli(tab):
        tv = {"doc": tv_doc, "sol": tv_sol, "pr": tv_pr}[tab]
        sel = tv.selection()
        if not sel:
            return
        i = int(sel[0])
        imp = st["imp"]
        if tab == "doc":
            d = st["docs"][i]
            st["sel"], st["pdf"] = ("doc", d), d["pdf"]
            testo = testo_documento(d, imp)
            v_dest.set(f"{DOCUMENTI[d['tipo']][2]} n. {d['numero']} del {gg(d['data'])} — {d['cliente']}"
                       + (f" (contatto: {d['contatto']})" if d["contatto"] else ""))
            numeri = d["telefoni"]
        elif tab == "sol":
            c = st["solleciti"][i]
            st["sel"], st["pdf"] = ("sol", c), None
            testo = testo_sollecito(c, imp)
            v_dest.set(f"Sollecito — {c['cliente']}: {len(c['fatture'])} fatture scadute, {euro(c['totale'])}")
            numeri = c["telefoni"]
        else:
            o = st["ordini"][i]
            st["sel"], st["pdf"] = ("pr", o), None
            testo = testo_pronto(o, imp)
            v_dest.set(f"Ordine n. {o['numero']} — {o['cliente']}")
            numeri = o["telefoni"]
            tv_righe.delete(*tv_righe.get_children())
            for x in o["righe"]:
                tv_righe.insert("", "end", tags=("pronto",) if x["pronta"] else ("attesa",),
                                values=(x["codice"], x["descrizione"], quantita(x["qta"]), quantita(x["giacenza"]), x["um"],
                                        "pronta" if x["pronta"] else "manca"))
        cb_tel.config(values=numeri)
        v_tel.set(numeri[0] if numeri else "")
        tx_msg.delete("1.0", "end")
        tx_msg.insert("1.0", testo)
        v_stato.set("")
        aggiorna_pdf()
        controlla_tel()

    def scegli_pdf():
        if not st["sel"] or st["sel"][0] != "doc":
            return
        p = filedialog.askopenfilename(title="PDF o Word del documento",
                                       filetypes=[("PDF o Word", "*.pdf *.docx *.doc"), ("Tutti i file", "*.*")],
                                       initialdir=st["imp"]["cartella_pdf"] if os.path.isdir(st["imp"]["cartella_pdf"]) else SCRIPT_DIR)
        if p:
            st["pdf"] = os.path.normpath(p)
            st["sel"][1]["pdf"] = st["pdf"]
            aggiorna_pdf()

    def togli_pdf():
        st["pdf"] = None
        aggiorna_pdf()

    b_pdf_apri.config(command=lambda: st["pdf"] and apri_file(st["pdf"]))
    b_pdf_scegli.config(command=scegli_pdf)
    b_pdf_togli.config(command=togli_pdf)

    def invia():
        if not st["sel"]:
            return
        numero = numero_whatsapp(v_tel.get(), st["imp"]["prefisso"])
        if not numero:
            raise ErroreSAP("Scrivi un numero di cellulare valido.")
        testo = tx_msg.get("1.0", "end").strip()
        if not testo:
            raise ErroreSAP("Il messaggio e' vuoto.")
        if len(testo) > 3500:
            raise ErroreSAP("Il messaggio e' troppo lungo per aprirlo in WhatsApp: accorcialo (per esempio togli qualche riga dall'elenco).")
        pdf = st["pdf"]
        if pdf and not os.path.isfile(pdf):
            raise ErroreSAP(f"Il file non c'è più:\n{pdf}")
        if pdf:
            v_stato.set("Preparo il PDF…")
            fin.update_idletasks()
            pdf = in_pdf(pdf)          # un documento Word diventa PDF (con Word o LibreOffice)
        tipo, ogg = st["sel"]
        copiato = False
        if pdf:
            try:
                copia_file_negli_appunti(pdf)
                copiato = True
            except Exception:
                copiato = False
        modo = apri_chat(numero, testo, st["imp"]["modo"])
        if tipo == "doc":
            chiave, num, nome_tipo = f"{ogg['tipo']}:{ogg['docentry']}", ogg["numero"], ogg["tipo"]
        elif tipo == "sol":
            chiave, num, nome_tipo = f"sollecito:{ogg['cardcode']}", "", "sollecito"
        else:
            chiave, num, nome_tipo = f"pronto:{ogg['docentry']}", ogg["numero"], "pronto" if ogg["stato"] != "parziale" else "parziale"
        scrivi_registro(nome_tipo, chiave, num, ogg["cliente"], "+" + numero, pdf)
        st["registro"] = leggi_registro()
        dove = "in WhatsApp" if modo == "desktop" else "in WhatsApp Web (nel browser)"
        if modo == "web" and st["imp"]["modo"] == "desktop":
            dove += ", perché WhatsApp per Windows non è installato su questo PC"
        if not pdf:
            v_stato.set(f"Chat aperta {dove} con il testo già scritto: controlla e premi Invio.")
        elif modo == "desktop" and copiato:
            v_stato.set(f"Chat aperta {dove}: 1) premi Invio per il testo  2) premi Ctrl+V per allegare il PDF  3) premi Invio.")
        else:
            mostra_in_cartella(pdf)
            v_stato.set(f"Chat aperta {dove}: 1) premi Invio per il testo  2) premi Ctrl+V per allegare il PDF, "
                        "oppure trascinalo nella chat dalla cartella che si è aperta  3) premi Invio.")
        # aggiorna la colonna "Aperto in WhatsApp" senza perdere la selezione
        tv = {"doc": tv_doc, "sol": tv_sol, "pr": tv_pr}[tipo]
        sel = tv.selection()
        if sel:
            valori = list(tv.item(sel[0], "values"))
            valori[-1] = st["registro"].get(chiave, "")
            tv.item(sel[0], values=valori, tags=("inviato",))

    b_invia.config(command=fai(invia))

    def al_cambio_scheda(_=None):
        n = nb.index(nb.select())
        if n == 1 and not st["solleciti"]:
            fai(carica_sol)()
        elif n == 2 and not st["ordini"]:
            fai(carica_pr)()

    nb.bind("<<NotebookTabChanged>>", al_cambio_scheda)
    fin.after(150, lambda: alto.sashpos(0, int(fin.winfo_height() * 0.55)))   # piu' spazio al messaggio
    fin.after(200, fai(cerca_doc))
    fin.mainloop()


if __name__ == "__main__":
    main()
