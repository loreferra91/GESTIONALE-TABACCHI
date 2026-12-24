# Simulazione giornaliera del fabbisogno

In Auto-Order, **Simulazione del fabbisogno** permette di scegliere 7, 14 o
30 giorni senza cambiare `GIORNI_COPERTURA_TARGET`, creare ordini o attivare
`AUTO_ORDER_ML_ENABLED`. L'endpoint di sola lettura è
`GET /api/auto-order/fabbisogno?giorni=7|14|30`.

Il previsore usa le vendite complete fino a ieri, separate per negozio e
vending. Stima una domanda per ciascun giorno futuro con medie recenti e un
fattore del giorno della settimana attenuato; i giorni di scorta sicuramente
esaurita non diventano falsi zeri di domanda. Se la disponibilità passata non
è verificabile, usa le vendite osservate e segnala quanti giorni restano
sconosciuti. La giacenza attuale entra nella simulazione successiva, non
come coefficiente che riduce artificialmente la domanda prevista.

La proiezione parte domani dalla giacenza attuale di ciascun canale. Aggiunge
le forniture pendenti con data al negozio il giorno indicato e mostra domanda,
scorta finale e domanda potenzialmente scoperta per giorno. Non presume
ricariche vending future. La consegna è accreditata all'inizio della data
prevista perché l'ora di arrivo è ignota: verificare manualmente il rischio
nel giorno di consegna. Non stima le vendite restanti di oggi. I pezzi
scoperti sono uno scenario, non una quantità d'ordine.

Il registro scorte del backup del 23 dicembre 2026 copre circa 16 giorni,
insufficienti per certificare una stima condizionata alla disponibilità su
30 giorni. L'esperimento storico sullo stesso backup ha due origini molto
sovrapposte per fase: miglioramento MAE finale del 1,66% su 7 giorni e del
16,25% su 14 giorni; nella fase precedente il modello a 14 giorni aumenta
la frequenza di sottostima. Il mensile non è valutabile in modo credibile
anche per import storici incompleti. Il modello resta sperimentale e non
supera il criterio di promozione del flag ML esistente.
