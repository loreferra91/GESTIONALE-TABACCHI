# Prova settimanale locale del ciclo mercoledì–venerdì

Il ciclo ordinario comunicato dall'operatore è: ordine entro mercoledì alle 11:00,
consegna **venerdì della stessa settimana**, due giorni dopo. Per esempio,
un ordine mercoledì 3 arriva normalmente venerdì 5. Con revisione degli ordini
ogni sette giorni, il periodo di protezione H9 è da **giovedì** fino al
**venerdì della settimana successiva**. Quel venerdì è la fine del periodo
di protezione, non la data ordinaria di consegna. Il programma confronta
la baseline attuale `media ultimi 7 giorni × 9` con un candidato fissato prima
della prova, `vendite ultimi 18 giorni / 2`. È una ricerca in sola lettura;
non prepara né conferma ordini e non attiva `AUTO_ORDER_ML_ENABLED`.

## 1. Congelare la previsione

Scaricare un backup completo **mercoledì prima delle 11:00 ora di Roma** e
subito creare lo snapshot locale:

```bash
python3 scripts/ml_weekly_shadow.py capture /percorso/backup-mercoledi.json \
  --output local_analysis/shadow-AAAA-MM-GG.json
```

Lo snapshot ordinario registra separatamente `ordinary_delivery_day` (+2),
`next_review_day` (+7) e `target_end` (+9). Se si vuole valutare prima degli
esiti uno stress test in cui **anche il prossimo ordine** impiega nove giorni,
congelare un secondo snapshot:

```bash
python3 scripts/ml_weekly_shadow.py capture /percorso/backup-mercoledi.json \
  --hypothetical-next-friday-delay \
  --output local_analysis/shadow-stress-AAAA-MM-GG.json
```

Questo scenario H16 assume un ritardo persistente: consegna +9 e revisione
+7. Non indica che il mercoledì si conoscesse già un ritardo, né che un solo
ordine rinviato renda H16 il nuovo orizzonte operativo. Se il fornitore
comunica solo venerdì 5 che l'ordine del 3 arriverà venerdì 12, occorre una
ripianificazione in quel momento con la scorta corrente e la nuova data di
ricezione di quell'ordine. Lo snapshot mercoledì resta la previsione H9
ordinaria. L'opzione H16 è un'analisi di sensibilità, non una conferma d'ordine.

Il programma verifica il backup e i parametri baseline 7/30/100%, fissa
coorte, previsioni, versioni e hash. Il file contiene codici prodotto: viene
creato con permessi `0600`, senza sovrascrivere file esistenti, e va tenuto
privato. Dentro il repository può essere scritto solo in `local_analysis/`,
ignorata da Git. Il backup potrebbe precedere le 11 e perdere import
avvenuti dopo lo snapshot; il report espone l'ora effettiva.

**Prima di conoscere le vendite target**, registrare il solo valore
`snapshot_sha256` in un commit firmato o registro append-only con timestamp.
Conservare il riferimento alla prova. L'hash interno da solo può essere
ricalcolato dopo i fatti e non certifica che la previsione sia prospettica.
Non pubblicare il file con i codici prodotto.

## 2. Valutare dopo l'assestamento degli import

Dopo la fine del periodo target scelto e **10 giorni completi** di assestamento, scaricare
un nuovo backup e calcolare il report:

```bash
python3 scripts/ml_weekly_shadow.py score local_analysis/shadow-AAAA-MM-GG.json \
  /percorso/backup-successivo.json \
  --output local_analysis/shadow-score-AAAA-MM-GG.json
```

Il report confronta gli stessi prodotti e canali della previsione congelata,
riporta MAE, frequenza e pezzi sottostimati aggregati e separati per negozio
e vending. Una singola settimana non basta per promuovere un modello. La
prova richiede più cicli, riconciliazione CSV completa, verifica di prodotti
esauriti o rimossi e documentazione del digest registrato prima degli esiti.
Il controllo della copertura effettiva dell'export CSV resta da aggiungere:
l'ultima vendita nel file non dimostra che l'export copra giorni senza vendite.
Gli snapshot `weekly_h9_shadow_v1` già creati restano leggibili e valutabili:
il loro H9 viene interpretato come periodo di protezione ordinario.

Il laboratorio `scripts/ml_horizon_lab.py` esamina separatamente scenari
storici 7/9/14/16 giorni. Usa i giorni disponibili al momento della previsione,
separa le giornate target di validazione e prova finale, e blocca una
promozione quando un canale aumenta le sottostime. Il backup del 23 dicembre
ha parametri fornitore ancora a zero: i numeri degli scenari storici non
provano un beneficio sugli ordini già effettuati.
