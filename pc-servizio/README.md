# Servizio Magazzino SAP

Riceve dai telefoni al posto delle finestre ed è sempre acceso, anche senza nessuno collegato al server.

| Porta | App | Dove finiscono i documenti |
|------|-----|-----|
| 8765 | Acquisti Magazzino | `export/ricevuti` |
| 8766 | Conta Magazzino, Etichette SAP (stampa) | `conteggi_ricevuti` |
| 8767 | Trasferimenti Magazzino | `export/ricevuti_trasferimenti` |

Rifà anche le anagrafiche per i telefoni agli orari di `config.ini` (se manca la sezione: 05:00 e 13:00):

```
[servizio]
orari_anagrafica = 05:00, 13:00
```

I documenti in SAP si creano sempre dalle finestre (Acquisti SAP, Etichette SAP › Inventario, Trasferimenti SAP),
con utente e password SAP. Quando c'è il servizio la finestra mostra "(riceve il servizio)" e trova già pronti i documenti arrivati.

## Installazione
1. Copiare `servizio_magazzino.py`, `installa_servizio.py` e i tre `.bat` nella cartella del programma Etichette SAP
   (con `config.ini`, `sap_clabel.py`, `acquisti.py`, `trasferimenti.py`).
2. Chiudere le finestre dei programmi.
3. Clic destro su `installa_servizio.bat` › Esegui come amministratore. Windows chiede la password dell'utente.

È un'operazione pianificata di Windows ("Servizio Magazzino SAP" in Utilità di pianificazione): parte all'accensione
del server con l'utente che l'ha installata, e ogni 5 minuti Windows la riaccende se si è fermata.

- Dopo aver copiato file `.py` nuovi: `riavvia_servizio.bat` (come amministratore).
- Per toglierlo: `togli_servizio.bat`.
- Diario: `export/servizio_magazzino.log`.
- Se cambia la password di Windows dell'utente: rilanciare `installa_servizio.bat`.
