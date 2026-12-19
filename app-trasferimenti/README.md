# Trasferimenti Magazzino – app Android

App per preparare **Richieste di trasferimento** tra due magazzini per SAP Business One.

- Articoli scelti con il codice a barre (fotocamera o palmare laser) oppure cercati per codice/descrizione.
- Per ogni articolo mostra la giacenza nel magazzino di partenza e in quello di arrivo; avvisa se la quantità
  supera la giacenza di partenza (la richiesta si può inviare lo stesso).
- Sul documento: magazzino di partenza, magazzino di arrivo (pulsante ⇄ per invertirli), note.
- **Invia al server**: con il telefono sul Wi-Fi aziendale il documento arriva direttamente al programma
  `pc-trasferimenti/trasferimenti.py` aperto sul server (porta 8767, codice di accesso mostrato nella finestra).
  Allo stesso modo l'app scarica l'anagrafica. In alternativa **Invia come file** (WhatsApp, email, Drive).
- Senza ubicazioni, lotti e numeri di serie.

## Programma sul server (`pc-trasferimenti`)
Copiare `trasferimenti.py` e `trasferimenti.bat` nella cartella del programma Etichette SAP
(usa lo stesso `config.ini` e `sap_clabel.py`). Avvio: doppio clic su `trasferimenti.bat`.

1. **Crea file anagrafica** → `export/anagrafica_trasferimenti.json` con articoli, codici a barre, magazzini e giacenze.
2. **Apri file del telefono** (o clic su un documento ricevuto) → controllo delle righe con SAP.
3. **Crea Richiesta di trasferimento in SAP** (DI API). La richiesta si trova in
   Gestione magazzino > Transazioni di magazzino > Richiesta di trasferimento; l'ufficio la copia in un
   Trasferimento di magazzino quando la merce si sposta davvero.

## Scaricare l'app
Sezione **Releases** del repository > **Trasferimenti Magazzino** > `TrasferimentiMagazzino.apk`.

## Compilazione
Automatica con GitHub Actions (`.github/workflows/app-trasferimenti.yml`). Interfaccia in `www/index.html`, progetto Capacitor 8 in `android/`.
