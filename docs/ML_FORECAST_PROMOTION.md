# Promozione controllata delle previsioni Auto-Order

Stato al 23 dicembre 2026: **ricerca**, nessun modello ML abilitabile. Il
risultato offline corrente non supera il criterio del 10%. Questo protocollo
definisce il percorso necessario per un modello futuro senza modificare gli
ordini in produzione durante la ricerca.

## 1. Congelare prima di osservare nuovi risultati

Conservare nel repository una scheda di esperimento con:

- identificativo e commit del codice del candidato, funzione di previsione e
  valori di ogni parametro;
- schema delle feature, momento della previsione in `Europe/Rome` e regola
  di disponibilità delle vendite (`created_at` e `first_seen_at` anteriori
  all'origine); nessun dato apparso dopo l'origine entra nelle feature;
- hash SHA-256 del backup iniziale, filtro della coorte per prodotto/canale,
  parametri baseline 7/30/100%, regola sulle vendite CSV senza timestamp;
- date e metriche fissate sotto, senza scelta del candidato sul periodo
  finale;
- responsabile della revisione e digest del report aggregato. Il backup
  originale resta fuori dal repository.

L'esperimento congelato il 23 dicembre non può usare il 23 dicembre come
prima giornata interamente nuova. Due finestre di 14 giorni possono iniziare
il **24 dicembre 2026**: validazione fino al **6 gennaio 2027**, prova finale
dal **7 al 20 gennaio**. Con dieci giorni aggiuntivi per gli import tardivi,
il primo backup utile è **31 gennaio 2027**. Il margine di dieci giorni
riduce il rischio di target incompleti ma non ne dimostra la completezza.

## 2. Valutazione retrospettiva e prospettica

Usare il riconciliatore delle vendite CSV già presente nel gestionale.
Fissare la coorte prima della validazione con soli dati allora disponibili.
Per ogni origine, ricostruire gli input noti a quell'ora; confrontare baseline
e candidato sugli stessi prodotti, canali e giorni. Scartare l'intera prova
se la riconciliazione necessaria rimane irrisolta. L'errore di previsione
giornaliero va misurato su target stabilizzati, distinguendo `NEGOZIO` e
`VENDING` oltre all'aggregato.

**Criterio minimo fissato prima della prova:** almeno cinque serie e cento
previsioni abbinate per l'aggregato; MAE del candidato almeno 10% inferiore
alla baseline sia in validazione sia nella prova finale; frequenza e pezzi
sottostimati non superiori alla baseline in entrambe le finestre. Pubblicare
anche bias, numerosità, esclusioni e risultati per canale. Un miglioramento
aggregato non promuove automaticamente un canale che peggiora la sottostima.

Una prova favorevole sul MAE è necessaria, non sufficiente per fare ordini.
Usare lo storico di giacenze e ricezioni per misurare, quando verificabile,
rotture di stock prima della consegna, pezzi eccedenti a fine orizzonte,
capitale immobilizzato e differenze di quantità/lotto. Registrare casi in
cui uno zero di vendita dipende da indisponibilità; senza questa evidenza
le metriche sulla domanda non dimostrano un beneficio sugli acquisti.

## 3. Ombra operativa, senza acquisti automatici

Se la prova prospettica supera il criterio, eseguire il candidato in **sola
lettura** accanto alla previsione corrente per un ciclo completo di ordini,
senza farne la quantità confermabile. Per ciascuna proposta confrontare
previsione, domanda poi osservata, scorte verificate, date reali di consegna,
quantità già ordinate e capacità vending. Conservare modello/versione,
parametri, hash degli input e motivi di esclusione. Una differenza non
spiegata o una fonte stale blocca la promozione.

La conferma Auto-Order 3.1 ha requisiti indipendenti: `readiness()` in
`backend/auto_order_3_operational.py` richiede qualità dati, storico nativo
e calendario consegne oppure lead time/review period reali; le righe con
fabbisogno non certificabile impediscono la proposta operativa. Il flag ML
non sostituisce queste verifiche.

Prima della prova in ombra va introdotto un controllo della freschezza **per
fonte**: oggi `data_quality` usa il massimo fra l'ultima vendita app e CSV.
Una vendita recente al banco può quindi mascherare un CSV vending non ancora
importato. Il controllo futuro deve confrontare l'ultimo import CSV e la
copertura attesa con l'orario reale delle decisioni d'ordine; un canale stale
deve restare fuori dalla promozione ML.
La data dell'ultima vendita nel file non dimostra che l'export copra un
intervallo senza vendite. Servono `export_as_of` (o attestazione equivalente),
`import_completed_at` e checksum del file: ricaricare un vecchio CSV non deve
rendere la fonte apparentemente fresca.

## 4. Integrazione minima dopo prova favorevole

Oggi `ml_backtest_gate()` confronta solo `RIDGE REGOLARIZZATA` con la
baseline su 28 origini attribuite alla data vendita. `choose_forecast()`
applica poi altre soglie per singolo prodotto. La ricerca offline e questo
gate **non sono equivalenti**: accendere il flag non installa il modello
studiato.

Una modifica futura deve:

1. registrare esplicitamente l'identificativo/versione del **modello
   validato** e le feature effettivamente disponibili al momento dell'ordine;
2. confrontare quel modello, non una Ridge con lo stesso nome di flag, con
   la baseline usando coorte, date e metriche del protocollo;
3. bloccare ML se report indipendente, fonte dati, parametri, canale o
   versione modello non corrispondono, oppure se l'ultimo import è troppo
   vecchio; includere versione e digest nella `policy_snapshot_key`;
4. preservare ricalcolo server-side, qualità per prodotto, lotti, capacità,
   calendario fornitore e audit già presenti; testare il blocco e la scelta
   del modello prima di consentire qualsiasi conferma 3.1.

Rilasciare prima il percorso in ombra. Solo dopo un secondo controllo degli
ordini simulati e delle metriche per canale considerare l'opt-in
`AUTO_ORDER_ML_ENABLED=1`. La revisione deve essere un risultato documentato,
non il semplice cambio di un parametro.

## 5. Spegnimento e audit

Se peggiorano MAE, pezzi sottostimati, qualità degli import o scorte
verificate, impostare `AUTO_ORDER_ML_ENABLED=0` per le nuove previsioni e
ricalcolare le bozze ancora aperte. Se è a rischio la conferma 3.1, anche
`AUTO_ORDER_3_1_ENABLED=0` blocca nuove conferme 3.1; gli ordini già
confermati restano storicizzati e ricevibili. Non riscrivere vendite o
ordini passati per adattarli al modello. Conservare report, versione,
snapshot e decisione di spegnimento nell'audit.
