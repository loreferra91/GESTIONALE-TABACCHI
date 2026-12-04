# Copia desktop offline indipendente

Stato: anteprima in PR #59. Il gestionale online e quello locale usano database
separati. Non esiste sincronizzazione automatica o trasferimento delle modifiche
locali verso Render.

## Preparazione

1. Installa MongoDB Community Server per la tua architettura. Il launcher usa
   solo il processo MongoDB locale sulla porta `127.0.0.1:27028` e avvia
   FastAPI su `127.0.0.1:18085`.
2. Nel gestionale online, apri **Parametri → Backup e scarica**. Conserva il file
   JSON in una cartella privata: contiene dati operativi leggibili.
3. Apri l'app desktop: il gestionale locale si avvia automaticamente. Quando
   lo stato indica che è pronto, scegli **Mostra accesso locale**, apri la
   finestra locale e inserisci lì le
   credenziali mostrate dal launcher. La sessione termina quando si arresta il
   backend locale. Se un primo avvio si interrompe subito, il launcher ritenta
   una volta. Su macOS, autorizza l'accesso al Portachiavi se compare la
   richiesta. Se l'avvio continua a fallire, usa **Riprova avvio locale**.
4. In **Parametri → Importa backup online**, seleziona il JSON e conferma.
   L'importazione valida formato, versione, collezioni, conteggi e checksum;
   accetta fino a 100 MB. Il database locale crea un backup interno prima della
   sostituzione.

## Lavoro quotidiano

Le operazioni locali usano la stessa interfaccia del gestionale online e un
MongoDB locale transazionale. Le funzioni che consultano siti esterni, come
l'aggiornamento dei listini ADM, richiedono comunque Internet.

Prima di importare un backup online più recente, usa **Backup e scarica** nella
finestra locale se vuoi conservare le modifiche locali. Il nuovo import le
sostituisce. Un backup locale può essere ripristinato dalla stessa pagina.

Il file JSON non è cifrato: proteggi la cartella e non condividerlo. La copia
interna al MongoDB locale non sostituisce un backup scaricato e custodito fuori
dal computer.

## Assistente Ollama locale (anteprima 0.1.6)

Apri **Assistente locale** dalla barra laterale della copia offline. Se Ollama
non è installato, premi **Installa Ollama**: l'app scarica l'installer ufficiale
`v0.40.21` da GitHub, ne verifica lo SHA-256 e lo apre. Completa l'installazione
di macOS o Windows e avvia Ollama. Su Windows l'installer è circa 2 GB; su Mac
circa 235 MB. È disponibile anche un collegamento al sito ufficiale.

Premi poi **Scarica il modello locale**. Il modello predefinito
`qwen3:4b-instruct` è circa 2,5 GB e viene scaricato una sola volta tramite
Ollama. Una volta pronto, le domande funzionano senza Internet. Il modello è
separato dal backup e non viene trasferito insieme al JSON.

L'assistente è disponibile solo nella modalità desktop indipendente. Può
contare, cercare e sommare in sola lettura nelle collezioni incluse nel backup;
ogni lettura è limitata e le ricerche più ampie potrebbero richiedere una
domanda più precisa. Le richieste al modello usano esclusivamente
`127.0.0.1:11434`; non selezionano modelli cloud e non inviano dati a Render.
Le risposte generate possono contenere errori: verifica i numeri nel gestionale
prima di usarli per operazioni o decisioni.

Il pulsante **AI locale** apre un pannello da ogni sezione del gestionale e
passa al modello il contesto della schermata corrente. L'assistente può
consultare tutte le collezioni del backup; per le domande semplici invia a
Ollama soltanto gli strumenti pertinenti. Il modello resta caricato nella
memoria del computer per 10 minuti dopo l'uso, per evitare di ricaricarlo a
ogni richiesta. Il consumo di memoria e la velocità dipendono dal modello e
dall'hardware del computer.

L'AI può preparare **rettifiche di giacenza negozio/vending**, **modifiche
della scorta minima** e **ordini Auto-Order locali**. Per un ordine puoi usare
tutte le righe suggerite o indicare codice e quantità di un articolo. L'ordine
richiede dati Auto-Order affidabili, è limitato a 30 righe nell'anteprima e
non viene inviato al fornitore. Prima di qualsiasi scrittura l'app mostra i
valori proposti e, per il vending, le colonne coinvolte. La proposta scade
dopo 10 minuti, si applica una sola volta solo premendo il pulsante di
conferma e viene rifiutata se i dati sono cambiati. Usa i normali controlli
e registri di audit del gestionale. Per vendite, contabilità e altri flussi
l'assistente fornisce analisi e rimanda alla relativa sezione per la
registrazione manuale.

**Controlla giacenze prodotti e vending** esegue un controllo diretto in sola
lettura, senza passare dal modello AI. Verifica giacenze negative, colonne
oltre capacità, codici vending senza prodotto e differenze fra il riepilogo
vending del prodotto e la somma delle colonne fisiche. Anche una domanda sulle
incongruenze delle giacenze usa questo controllo. Il risultato distingue una
copia ancora vuota da un controllo senza anomalie; se una collezione supera
20.000 righe, indica che la verifica è parziale.
