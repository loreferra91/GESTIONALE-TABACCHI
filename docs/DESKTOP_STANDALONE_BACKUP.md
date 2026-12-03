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
   backend locale.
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
