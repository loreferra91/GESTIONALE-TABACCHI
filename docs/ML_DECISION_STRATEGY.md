# Strategia alternativa: misurare le decisioni di riordino

## Decisione da migliorare

L'errore di previsione di una giornata è solo un indicatore intermedio. Un
ordine serve a coprire la domanda fino alla consegna e alla revisione
successiva. La nuova ricerca deve confrontare la **domanda cumulata del
periodo di protezione** e, quando le scorte storiche sono verificabili, gli
esaurimenti e i pezzi rimasti dopo la consegna.

Questo obiettivo resta separato dal flag `AUTO_ORDER_ML_ENABLED`. Il gate
attuale richiede almeno 10% di riduzione del MAE giornaliero per la Ridge;
un successo sulla domanda cumulata non autorizza da solo quel flag.

## Prerequisiti osservati nel backup del 23 dicembre

- `AUTO_ORDER_WEEKLY_FRIDAY=0`, `AUTO_ORDER_LEAD_TIME_GG=0` e
  `AUTO_ORDER_REVIEW_PERIOD_GG=0`. Il simulatore non applica quindi ancora
  il ciclo operativo confermato dall'utente: **ordine entro mercoledì alle
  11:00, consegna venerdì della stessa settimana**. Per un ordine del
  mercoledì 3 in orario, la consegna ordinaria è venerdì 5 (+2);
  la revisione torna dopo sette giorni. Il periodo di protezione principale
  termina venerdì 12 (+9): è **H9**, non la data prevista di arrivo della
  merce del 3. Una consegna eccezionale venerdì 12 riguarda quell'ordine;
  se comunicata venerdì 5, richiede una nuova pianificazione con la scorta
  aggiornata. Solo se il lead time di nove giorni persiste anche per gli
  ordini successivi, `9 + 7 = H16` descrive un periodo di protezione.
- Ci sono sette ordini fornitore, dei quali tre risultano ricevuti, e sette
  registrazioni di ricezione merce, tutte di venerdì. Sono troppo poche
  per stimare l'affidabilità della consegna o i ritardi; le date
  ordine/ricezione vanno collegate e verificate. Il gestionale dispone già
  della modalità `AUTO_ORDER_WEEKLY_FRIDAY`: il codice accetta anche
  mercoledì **prima** delle 11:00 per la consegna dello stesso venerdì,
  imposta sette giorni fra revisioni e considera lunedì solo preferito.
  Attivarla cambierebbe la pianificazione; prima serve una revisione delle
  fonti, delle festività e della readiness 3.1.
- Il registro continuo dei movimenti di scorta inizia l'8 dicembre 2026.
  Uno zero di vendite a novembre non dimostra che la domanda fosse zero.
- La previsione CSV va ricostruita con i soli eventi già importati alla data
  dell'ordine. La data dell'ultima vendita non prova che l'export copra gli
  intervalli senza vendite.

## Esperimento offline

1. Per ogni data di decisione `t`, fissare prima il canale, le referenze
   ammissibili, il calendario fornitore e l'orizzonte `H = lead time +
   intervallo di revisione`. L'orizzonte operativo principale è **9 giorni**
   se l'ordine parte mercoledì entro le 11:00 e arriva venerdì della stessa
   settimana. Valutare 7 e 14 giorni solo come **scenari di ricerca**;
   H16 è uno stress test di ritardo persistente, non la conseguenza
   automatica di una singola consegna differita.
2. Costruire le feature con vendite aventi `created_at` e eventi CSV con
   `first_seen_at` anteriori a `t`. Riconciliare le copie CSV con la procedura
   già usata dal gestionale. Lasciare assestare gli import tardivi prima di
   misurare il target `Y(t,H) = somma vendite da t+1 a t+H`: il simulatore
   `plan_inventory()` parte dalla scorta live e proietta il consumo
   giornaliero completo da domani.
   L'eventuale domanda residua del mercoledì prima della chiusura resta un
   limite separato, perché la scorta live comprende già le vendite avvenute
   e il planner non stima il consumo intragiornaliero rimanente.
3. Confrontare sulla **stessa coppia prodotto/canale/data** la baseline
   attuale (`H × previsione giornaliera`) e il candidato. Metriche: MAE della
   domanda cumulata, pezzi e frequenza di sottostima, bias e copertura delle
   referenze. Pubblicare risultati separati per negozio e vending.
4. Le finestre di `H` giorni iniziate ogni giorno si sovrappongono: non
   trattarle come osservazioni indipendenti. Per una prova finale usare
   origini di revisione non sovrapposte oppure intervalli di confidenza per
   blocchi di settimana e prodotto, insieme a più finestre prospettiche.
   Anche le coppie della stessa referenza nello stesso giorno condividono
   condizioni di domanda; il semplice conteggio di 1.246 coppie non misura
   1.246 prove indipendenti. Congelare modello, date e criteri prima di
   osservare i risultati finali.

## Prova in ombra sugli ordini

Con scorte iniziali, arrivi datati, lotti e capacità vending uguali per
baseline e candidato, calcolare entrambe le proposte con `plan_inventory()`.
Registrare quantità e costo di acquisto stimato, giorni di copertura e
divergenze. Valutare poi contro **giacenze e ricezioni effettive**; il campo
`simulated_stockouts_2/3` del confronto Auto-Order è una simulazione basata
sulla previsione, non un esaurimento osservato.

Il planner attuale riceve una domanda **giornaliera costante** per canale.
Una previsione diretta del totale su `H` giorni può essere usata per
confrontare le quantità, ma non descrive in quali giorni la domanda arriva:
da sola non migliora la stima di un esaurimento prima della consegna. Per
usarla operativamente servirà una distribuzione giornaliera del totale,
convalidata separatamente, oppure un'estensione del simulatore che accetti
un vettore di domanda per giorno.

Se la scorta è arrivata a zero, le vendite osservate possono essere domanda
censurata. Escludere o delimitare questi episodi nel confronto economico;
non assegnare domanda inventata. Presentare separatamente giorni di
esaurimento verificati, possibili vendite perse, giacenza finale positiva e
capitale immobilizzato. Un costo unico richiede che il titolare approvi
prima i pesi di rottura, capitale e gestione ordine; in assenza di tali
pesi mostrare un confronto per metrica senza sommarle arbitrariamente.

## Soglia e integrazione

La prima verifica offline sul backup del 23 dicembre usa scenari da 7 e 14
giorni e il periodo di protezione del ciclo settimanale da 9 giorni, con target `t+1..t+H`.
Le coppie baseline/candidato sono abbinate e le date target di validazione
e prova finale non si sovrappongono fra le due fasi. I risultati restano
esplorativi perché le origini entro una fase condividono molti giorni di
target e lo storico scorte non consente di misurare rotture reali:

| Orizzonte | MAE meglio in validazione | MAE meglio nel periodo finale | Esito |
| --- | ---: | ---: | --- |
| 7 giorni, scenario | 2,85% | peggiora 5,48% | Non supera |
| 9 giorni, mercoledì | 19,61% | 3,49% | Non supera; cresce la frequenza di sottostima finale |
| 14 giorni, scenario | 25,39% | 11,67% | Non supera; vending peggiora in MAE e sottostima finale |

Il caso operativo da 9 giorni dispone soltanto di due mercoledì per fase.
Le 198 coppie prodotto/canale per fase condividono quei due giorni di
decisione e non costituiscono 198 prove indipendenti. Il vantaggio del
14 giorni è su un orizzonte ipotetico e non giustifica il cambio del ciclo
reale. I numeri sono nel report locale `local_analysis/ml_horizon_2026-12-23.json`.

## Raccolta prospettica del mercoledì

`scripts/ml_weekly_shadow.py` può congelare, da un backup creato mercoledì
**prima delle 11:00 ora di Roma**, le previsioni baseline e candidata per
prodotto/canale. Il file va tenuto in `local_analysis/` (ignorata da Git);
contiene codici prodotto e viene creato con permessi privati. Il programma
confronta poi quelle previsioni con le vendite da giovedì al venerdì della
settimana successiva (periodo di protezione H9, mentre la consegna ordinaria
è il venerdì della stessa settimana), solo dopo dieci giorni completi di assestamento degli
import CSV. Ripetere per più mercoledì: una singola decisione non certifica
un vantaggio.

```bash
python3 scripts/ml_weekly_shadow.py capture /percorso/backup-mercoledi.json \
  --output local_analysis/shadow-YYYY-MM-DD.json
python3 scripts/ml_weekly_shadow.py score local_analysis/shadow-YYYY-MM-DD.json \
  /percorso/backup-successivo.json \
  --output local_analysis/shadow-score-YYYY-MM-DD.json
```

Un secondo snapshot opzionale `--hypothetical-next-friday-delay` congela H16
come stress test di ritardi persistenti prima di conoscere gli esiti. Non
registra una data di consegna promessa. Se il ritardo del singolo ordine viene
comunicato il venerdì, serve una ripianificazione in quel momento basata sulle
scorte effettive e sulla nuova data di arrivo, separata dalla prova mercoledì.

Il checksum interno rileva modifiche accidentali, ma da solo non prova che
la previsione esistesse prima delle vendite. Per una prova prospettica
verificabile, registrare **solo il digest dello snapshot** in un log con
timestamp indipendente prima del periodo target; tenere privati i dettagli
per prodotto. Il report aggregato resta di ricerca fino a questa verifica,
alla conferma della copertura CSV e alla disponibilità di scorte fisiche
attendibili.

La soglia del 10% sul MAE giornaliero resta valida per l'attuale percorso
ML. Se la nuova strategia migliora solo l'orizzonte d'ordine, si potrà
proporre una **politica di riordino distinta**, con criterio e parametro
espliciti, dopo prova prospettica e revisione. Non rinominare il vantaggio
sull'orizzonte come superamento del gate ML. Prima di ogni conferma restano
obbligatori i controlli Auto-Order 3.1 su qualità dati, calendario,
fabbisogno e scorte per prodotto.
