# Controllo sviste sulla bozza Auto-Order

La sezione **Controllo sviste sull'ordine** mette in evidenza i prodotti da
riesaminare prima di salvare l'ordine fornitore. Usa il confronto previsionale
Auto-Order 3.1 come seconda opinione sulla bozza corrente, inclusi gli articoli
esclusi dalla bozza. Non modifica quantità, parametri, scorte o ordini e non
attiva `AUTO_ORDER_ML_ENABLED`.

Le segnalazioni sono ordinate per priorità:

1. Possibile esaurimento prima di una fornitura pendente o articolo omesso
   dalla bozza quando il confronto calcola un fabbisogno verificabile.
2. Vendite osservate in accelerazione o forte differenza tra quantità in bozza
   e quantità calcolata dalla previsione alternativa.
3. Possibile eccedenza rispetto alla previsione alternativa.

Il controllo di accelerazione usa solo giorni commerciali **completi**: le
vendite degli ultimi 7 giorni sono confrontate con quelle dei 21 precedenti.
Per limitare i falsi allarmi richiede almeno 28 giorni di storico, almeno 5
pezzi negli ultimi 7 giorni, un incremento di almeno 0,5 pezzi al giorno e
un tasso recente almeno 1,75 volte quello precedente. Descrive un aumento
delle **vendite registrate**, non una probabilità calibrata di aumento della
domanda. Gli esaurimenti storici e gli import CSV tardivi possono ancora
alterare l'interpretazione.

Le quantità della previsione alternativa sono presentate come confronto solo
se la riga ha qualità `OSSERVABILE` e nessuna anomalia. Altrimenti la sezione
chiede di verificare i dati e non usa la quantità calcolata come consiglio.
Anche una qualità globale diversa da `DATI_AFFIDABILI` impedisce di presentare
la quantità alternativa come attendibile. Se il calendario fornitore non ha
la modalità settimanale o entrambi lead time e periodo di revisione positivi,
il confronto delle quantità è sospeso; resta disponibile il controllo degli
andamenti. Una differenza di quantità viene evidenziata quando raggiunge almeno un lotto
e metà della quantità alternativa; il limite è una soglia di revisione,
non una regola di riordino validata. Il rischio prima della fornitura resta
visibile anche quando la qualità della previsione è incerta.
Se sono presenti segnalazioni, la finestra di conferma le ripete e richiede
una presa visione esplicita. La conferma finale resta soggetta ai controlli
server già esistenti.

## Verifica successiva

I test automatici verificano ordinamento, dati incerti, uso dei soli giorni
completi e assenza di modifiche alla bozza. Per valutare se le segnalazioni
aiutano davvero l'operatore, registrare per più cicli settimanali quante
segnalazioni hanno individuato una svista, quante erano falsi allarmi e quali
articoli problematici non sono stati segnalati. Fissare le soglie prima della
valutazione; i test del codice non misurano queste prestazioni operative.
