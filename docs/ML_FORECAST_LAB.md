# Verifica locale delle previsioni

## Obiettivo

Verificare se una previsione alternativa riduce l'errore assoluto medio
(MAE) giornaliero di almeno il 10% rispetto alla baseline 7/30/100%, senza
aumentare la frequenza **né i pezzi** sottostimati. Un buon MAE non dimostra
da solo meno esaurimenti o minori costi d'ordine. Nessuno dei programmi qui
descritti modifica il database, la WebApp o `AUTO_ORDER_ML_ENABLED`.

Il laboratorio usa le funzioni di riconciliazione già presenti nel progetto;
non aggiunge librerie o servizi. Il backup resta locale. Il report contiene
solo dati aggregati e l'hash del file.

## Due verifiche con scopi diversi

`scripts/ml_forecast_lab.py` confronta ridge, medie mobili, Croston e blend
fissi sulle vendite finali attribuite alla data di vendita. Serve a esplorare
modelli, ma una vendita CSV importata in ritardo compare in una previsione
storica che in quel momento non poteva conoscerla. Il report è marcato come
esplorativo e non autorizza un'attivazione.

`scripts/ml_forecast_asof_lab.py` ricostruisce per ogni giorno le vendite e
gli eventi CSV **già registrati prima di quel giorno**. Usa le vendite finali
riconciliate come risultato da prevedere, una coorte fissata prima della
validazione e un margine di 10 giorni fra backup e ultimo giorno valutato.
Confronta per ora un solo candidato prefissato, la media degli ultimi tre
giorni, con la baseline attuale. Quel candidato è una regola statistica, non
un nuovo modello ML pronto per la WebApp.

```bash
python3 scripts/ml_forecast_asof_lab.py /percorso/backup.json \
  --settlement-days 10 \
  --output local_analysis/ml_forecast_asof_nuovo.json
```

Entrambi i programmi verificano conteggi e checksum del backup prima di
leggerlo. Il programma as-of fallisce se la riconciliazione CSV storica resta
irrisolta. Il margine di 10 giorni riduce il rischio di target incompleti,
ma non ne prova la completezza; 1.848 vendite storiche nel backup attuale
non conservano l'ora di registrazione. Nessuna di esse appartiene ai 28
giorni valutati, ma 1.204 ricadono nello storico disponibile prima della
validazione.

## Risultati sul backup del 23 dicembre 2026

Il primo laboratorio escludeva 33 prodotti con vendite vending storiche prive
di `csv_event_key`. Rappresentavano 5.128 di 9.010 pezzi nella finestra di
90 giorni. Il riuso del riconciliatore operativo abbina 325 righe a 79 eventi
canonici, identifica 246 copie in eccesso e lascia zero righe irrisolte.
La coorte esplorativa passa da 48 a 92 serie. Con i candidati iniziali nessuno
rispetta il limite sulla sottostima nel periodo di selezione.

Il confronto più realistico usa come ultimo target il **12 dicembre**, con
validazione 15–28 novembre e periodo finale 29 novembre–12 dicembre. Su
89 serie e 1.246 previsioni per periodo, la media a tre giorni ottiene:

| Periodo | MAE baseline | MAE candidato | Miglioramento | Pezzi sottostimati baseline → candidato |
| --- | ---: | ---: | ---: | ---: |
| Validazione | 0,929374 | 0,914660 | 1,58% | 567,7 → 593,0 |
| Finale esplorativo | 0,993121 | 0,911182 | 8,25% | 613,7 → 589,0 |

Il **10% non è raggiunto** e nella validazione peggiora la sottostima in
pezzi. Nel vending, anche il periodo finale mostra più pezzi sottostimati
(90,4 → 98,7) nonostante un MAE minore. Questi periodi sono già stati
consultati durante la ricerca e non valgono come nuova prova indipendente.
Una ricerca limitata alla sola validazione su modelli con giorno della
settimana e Ridge addestrata su più prodotti non ha migliorato la baseline:
MAE rispettivamente almeno 0,933573 e 0,968781 contro 0,929374. Nessuno
è stato promosso o verificato sul periodo finale.

Lo screening riproducibile di 11 candidati in
`scripts/ml_candidate_screen.py` non legge il periodo finale. Il migliore
che rispetta sia la frequenza sia i pezzi sottostimati migliora il MAE del
**3,13%**. Una regola che abbassa sempre la previsione nei giorni deboli
arriva all'**8,04%**, ma aumenta i pezzi sottostimati da 567,7 a 670,3.
Il 55,46% delle 1.246 giornate prodotto/canale in validazione ha zero
vendite: riconoscere uno zero di vera domanda da uno causato da scorta
assente o import tardivo è il limite principale dei soli dati di vendita.

Il controllo aggregato in `scripts/ml_data_readiness.py` misura la freschezza
delle fonti e la copertura del registro scorte. Nel backup del 23 dicembre,
1.497 delle 2.011 vendite CSV nei 90 giorni sono state registrate almeno
un giorno dopo la vendita (p95 tre giorni, massimo nove). Il registro dei
movimenti di scorta inizia solo l'8 dicembre; non può certificare gli
esaurimenti delle settimane di validazione di novembre. Una soluzione ML
credibile richiede prima import CSV prima delle decisioni d'ordine e una
storia continua di disponibilità fisica. Il modello candidato successivo è
una previsione a due stadi, probabilità di vendita e pezzi condizionati alla
vendita, addestrata solo su feature note al momento della previsione e
calibrata su MAE, frequenza e pezzi sottostimati.
All'inizio degli ultimi 28 giorni analizzati, nei sette giorni precedenti
mancavano ancora in media 22,39 pezzi di vendite poi registrate, di cui
19,18 da CSV vending. Il controllo della freschezza va fatto al momento
della previsione, separatamente per negozio e vending.

## Cosa serve per l'attivazione

1. Congelare modello, parametri, coorte e criterio prima di osservare nuovi
   giorni di vendita. Raccogliere un backup successivo con giorni di target
   nuovi e abbastanza tempo per gli import CSV tardivi. Per due finestre
   interamente nuove di 14 giorni dopo il congelamento del 23 dicembre,
   con 10 giorni di margine, il primo backup utile sarebbe **dal 31 gennaio
   2027**. Validazione: 24 dicembre–6 gennaio; periodo finale: 7–20 gennaio.
2. Ripetere la valutazione as-of, distinta per negozio e vending. Richiedere
   almeno 5 serie e 100 previsioni abbinate, almeno 10% di MAE in meno,
   nessun aumento della frequenza e dei pezzi sottostimati in validazione
   e nel nuovo periodo finale.
3. Verificare anche giacenze storiche, esaurimenti e conseguenze sugli ordini.
   Le vendite a zero possono nascondere prodotti non disponibili.
4. Solo dopo una prova favorevole, integrare **lo stesso modello** nel gate
   operativo di `backend/forecasting/model_selection.py` e verificare la
   scelta per prodotto. Oggi quel gate accetta soltanto la Ridge regolarizzata;
   un risultato positivo del laboratorio non attiverebbe automaticamente
   un candidato nuovo.

La media a tre giorni è una candidata per la domanda, ma **non è ML**. Per
abilitare specificamente `AUTO_ORDER_ML_ENABLED` occorre trovare e validare
un modello ML sullo stesso protocollo; rinominare una media mobile non
soddisferebbe il requisito.

Il percorso completo per una prova futura, l'integrazione nel gate operativo
e lo spegnimento è in `docs/ML_FORECAST_PROMOTION.md`.
La strategia distinta per il ciclo reale mercoledì–venerdì è in
`docs/ML_DECISION_STRATEGY.md`; la raccolta prospettica settimanale è in
`docs/ML_WEEKLY_SHADOW.md`.
