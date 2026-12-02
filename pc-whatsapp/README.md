# WhatsApp SAP

Programma per Windows che manda su WhatsApp documenti e avvisi presi da SAP Business One.
Legge SAP in sola lettura (stesso `config.ini` e `sap_clabel.py` del programma Etichette SAP).

- **Documenti:** Offerte, Ordini cliente, DDT e Fatture. Testo già scritto e PDF ufficiale di SAP,
  trovato nella cartella dei PDF dal numero del documento (il nome del file deve contenerlo).
- **Solleciti:** clienti con fatture scadute; il messaggio elenca fatture, scadenze e residui.
- **Merce pronta:** ordini cliente aperti con la merce disponibile in magazzino, tutta o in parte.
- **Impostazioni:** firma, cartella dei PDF, prefisso, testi dei messaggi con i campi
  `{cliente} {contatto} {numero} {data} {totale} {rif} {scadenza} {azienda} {elenco}`.

Il programma non invia da solo: apre la chat del cliente in WhatsApp per Windows con il testo pronto
e mette il PDF negli appunti. Si preme Invio, poi Ctrl+V e Invio per il PDF.
Ogni apertura è registrata in `export/whatsapp_inviati.csv`.

## Installazione
Copiare `whatsapp_sap.py` e `whatsapp.bat` nella cartella del programma Etichette SAP.
Serve WhatsApp per Windows (Microsoft Store) collegato al numero aziendale. Avvio: doppio clic su `whatsapp.bat`.
