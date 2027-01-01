# Auto-Order: replay offline e protocollo pilota

Stato: strumenti predisposti su un branch dedicato; pilota non avviato. La fotografia della produzione, i codici del campione e i file di cattura restano in `local_analysis/`, ignorato da Git. Nessun parametro o ordine operativo viene modificato da questi strumenti.

## Fotografia privata

Usare soltanto GET `/api/parametri`, `/api/auto-order`, `/api/auto-order/confronto` e `/api/auto-order/forniture` per acquisire i riferimenti. Registrare istante Europe/Rome e UTC, valore persistito, default nel codice, valore effettivo, versione della politica, watermark, versioni di inventario/parametri/ordini e chiavi di snapshot prima/dopo. Un confronto non disponibile o chiavi diverse impongono parità NON VERIFICATA. Flag di abilitazione, politica selezionata e politica registrata negli ordini sono fatti distinti. La data dell'ultima vendita non certifica la copertura CSV. Non mettere il rapporto con valori operativi in Git.

I codici pilota devono essere fissati prima di osservare gli esiti, usando quattro prodotti ad alta rotazione, due a rotazione media e due intermittenti; includere righe escluse, bloccate e senza proposta. Salvare la lista privata in `local_analysis/auto_order_pilot_cohort.json`.

## Simulazione e controllo di parità

`scripts/auto_order_performance.py` è uno strumento offline. `capture` esegue soltanto i GET autorizzati, due volte `/api/auto-order`; rifiuta redirect e salva JSON privato con permesso 0600. Se il confronto restituisce 503, conserva una cattura parziale e la dichiara incompleta. `replay` richiede un backup v1 integro, verificato con hash e conteggi, lo carica in `mongomock_motor` e richiama le funzioni del server con un istante fisso. Non parte alcun ASGI startup collegato ad Atlas. L'output include ogni codice, anche escluso/zero, i target 7/10/14/21 ammessi, fabbisogno prima del lotto, quantità calcolata e ordinabile, blocchi, arrivi, stock a orizzonte comune e variazioni ordinate. Separa inoltre test diagnostici con una leva alla volta: lotto 1, sicurezza 1,15, lead time +2 giorni e calendario venerdì. Questi non sono multipli o calendari approvati per ordinare. La parità diventa `VERIFIED` solo con riferimento live stabile e concordanza per codice; altrimenti le raccomandazioni sono sospese. Le alternative non sono ordini osservati.

Il Gestionale espone i backup già esistenti tramite GET `/api/backup` e GET `/api/backup/{snapshot_id}/download`. Scaricare un backup completo già creato permette un replay **storico** in sola lettura. Verificare che l'export dichiari consistenza `snapshot`, che il verificatore passi e che l'ora di creazione sia annotata. Non creare un nuovo backup tramite POST per questa analisi: può scrivere nella produzione. Un backup anteriore a vendite, import o ordini successivi non rappresenta le scorte correnti e non fornisce parità con una risposta HTTP più recente.

Con lead time positivo, il ramo 2.0 usa `lead + review` per l'orizzonte e la quantità può non cambiare al variare del solo target; il ramo 3.1 usa `lead + max(target, review)`. Il calendario settimanale è un esperimento separato da attivare soltanto se configurato. Il caso settimanale obbligatorio è sintetico: mercoledì 10:30, lead 2, review 7, domanda 1, scorta 8, fattore 1,15, lotto 10 produce orizzonti 9/16, obiettivi 11/19, netti 3/11 e quantità 10/20. Il netto aumenta di 8; il margine del lotto aumenta di 2. Con lotto 1 si ottengono 3/11. Lo storico insufficiente può bloccare la conferma nonostante un calcolo positivo. Il raddoppio da solo non prova un difetto.

Comandi, con file privati fuori dai file versionati:

```bash
python3 scripts/auto_order_performance.py capture --base-url https://gestionale-tabacchi.onrender.com --output local_analysis/capture-YYYYMMDD.json
python3 scripts/verify_backup_export.py /percorso/backup-v1.json
python3 scripts/auto_order_performance.py replay /percorso/backup-v1.json --reference local_analysis/capture-YYYYMMDD.json --output local_analysis/replay-YYYYMMDD.json
```

Fornire `GESTIONALE_READ_USERNAME` e `GESTIONALE_READ_PASSWORD` tramite un gestore locale dei segreti. Non mettere le credenziali nella riga di comando, nella cronologia shell o nei log condivisi. Un backup v1 verificato permette una fotografia storica reale. Per confrontarla con una proposta live occorrono dati coerenti con **lo stesso istante di decisione**, due letture HTTP stabili e la risposta del confronto 3.1. In loro assenza, la parità rimane `NOT_VERIFIED`. Le chiavi stabili prima/dopo sono un controllo aggiuntivo e non ricostruiscono la prima bozza dell'operatore.

## Protocollo pilota, bozza datata 1 gennaio 2027

Durata proposta: otto cicli consecutivi dalla prima decisione registrata, da avviare solo dopo conferma delle soglie commerciali. Non attribuire indipendenza alle 64 combinazioni SKU/settimana. Una settimana di servizio è `[consegna prevista A, consegna prevista successiva B)`; separare indisponibilità prima di A, prima dell'arrivo fisico e dopo. Registrare la prima bozza (inclusi gli avvisi di `orderReview.js`) prima di qualunque ricalcolo, poi ogni revisione, invio, carico parziale, annullo e residuo con riferimento d'ordine verificato. L'ora di registrazione e l'ora di arrivo fisico sono campi distinti.

Orari proposti: all'apertura, immediatamente prima di ogni invio d'ordine, alla consegna prevista, dopo ogni carico fisico e prima della consegna successiva. La prima attività giornaliera è un riscontro puntuale, non una conta fisica. Per ogni codice registrare negozio e **ogni colonna vending attiva**. Usare `0` verificato, `BL` bloccato, `ND` ignoto, `NA` non applicabile; una vending a zero richiede tutte le colonne attive verificate vuote. Annotare CSV mancante/tardivo, scarto fra app e fisico, chi ha compiuto la conta solo se identificabile, e motivo delle modifiche. Un guasto nella raccolta non deve interrompere il banco né duplicare ordini.

Soglie **in bozza** da validare prima dell'avvio: copertura dei controlli almeno 90% di quelli previsti; tolleranza di ritardo 1 giorno; scorta minima del negozio almeno la riserva configurata (2 per SKU vending, salvo minimo per SKU più alto); massimo pre-consegna per codice = massimo commerciale concordato, non dedotto dal modello. Il 90% e il giorno di tolleranza sono ipotesi operative da confermare, non fatti storici. Finché non validati, non classificare successo/fallimento su copertura, ritardi o eccedenze. Criterio di arresto proposto: due osservazioni fisiche consecutive di indisponibilità di uno SKU ad alta rotazione o una divergenza non spiegata fra carico e riferimento d'ordine; segnalare e tornare alla verifica manuale, senza modifica automatica di politica.

Consuntivo settimanale per codice/canale: controlli validi/previsti e mancanti; controlli a zero/validi, episodi e durata accertata; `max(0, fisico totale prima di B - massimo concordato)` oppure ND; righe modificate/confrontabili e pezzi aggiunti/tolti; quantità ricevuta alla scadenza/inviata, ritardi, residui, annulli; avvisi confermati, falsi e mancati. Separare domanda osservata, politica e fornitore. Le vendite durante un esaurimento possono sottostimare la domanda; non inventare vendite perdute. ML shadow rimane nel laboratorio separato `scripts/ml_weekly_shadow.py` e richiede le sue condizioni di ammissione; il flag attivo non le sostituisce.

Il registro locale `scripts/auto_order_pilot.py` usa SQLite standard, un ID evento unico, retry idempotente, correzioni append-only e riferimento verificato per le ricezioni. La pagina opzionale `/auto-order/performance` è invisibile finché `REACT_APP_AUTO_ORDER_PERFORMANCE_ENABLED=1`; visualizza report offline e scarica eventi JSON da tablet, senza API di scrittura né conversione in ordine. Quando la funzione è attiva, Auto-Order conserva la prima bozza e gli avvisi calcolati da `orderReview.js` nella `sessionStorage` del browser prima di modifiche o ricalcoli; la pagina Performance permette di esportarli. Se il salvataggio locale fallisce, Auto-Order mostra un avviso. Questa cattura non è un audit server né una prova dell'ordine inviato e va esportata prima di chiudere la sessione. Il rilascio/attivazione non fa parte di questo branch.

```bash
python3 scripts/auto_order_pilot.py --ledger local_analysis/pilot.sqlite init
python3 scripts/auto_order_pilot.py --ledger local_analysis/pilot.sqlite import-capture local_analysis/capture-YYYYMMDD.json local_analysis/auto_order_pilot_cohort.json 2027-W01
python3 scripts/auto_order_pilot.py --ledger local_analysis/pilot.sqlite import-draft /percorso/first-draft.json 2027-W01
python3 scripts/auto_order_pilot.py --ledger local_analysis/pilot.sqlite record /percorso/evento.json
python3 scripts/auto_order_pilot.py --ledger local_analysis/pilot.sqlite report 2027-W01
```

Il rapporto CLI è intenzionalmente descrittivo: conta eventi e controlli validi per articolo/canale, ma **non** certifica da solo episodi, eccedenze, performance o causalità. Per farlo servono gli eventi accoppiati e le soglie approvate. Una futura analisi bayesiana dovrà specificare evento, prior giustificati, dipendenza tra settimane/SKU e sensibilità; nessuna percentuale viene anticipata.

Inizializzare il registro prima del pilota non avvia il primo ciclo. Verificare `event_count: 0` nel report iniziale e conservare backup, replay, coorte e registro solo nella cartella privata ignorata da Git. Acquisire la prima bozza nel momento della decisione effettiva, anche se cade di lunedì; non usare un replay di un backup precedente come proposta originale.

## Verifiche e prossima decisione

Eseguiti sul branch: `python3 -m pytest backend/tests -q --disable-warnings` (732 passed, 37 skipped), `python3 -m compileall -q backend scripts/auto_order_performance.py scripts/auto_order_pilot.py` (pass), `cd frontend && yarn test:ci --runInBand` (120 passed), `cd frontend && yarn build` (pass). Il test sintetico settimanale e il registro sono inclusi. La suite frontend ha emesso un messaggio jsdom preesistente su `window.scrollTo` in `Prodotti`, senza fallire. Non sono stati verificati con osservazioni future il pilota, la parità live, gli esiti economici o l'utilità reale degli avvisi.

Prima azione operativa: ottenere capture e backup v1 coerenti con la stessa decisione, completare la parità e verificare la coorte prima degli esiti. Poi approvare in un'unica decisione massimi pre-consegna per gli otto codici, minimi per canale, tolleranza ritardi, copertura minima e criterio di arresto. Solo dopo si può fissare la data di avvio.
