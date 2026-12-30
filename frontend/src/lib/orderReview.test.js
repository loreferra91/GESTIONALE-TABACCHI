import { reviewOrder } from "./orderReview";

const row = changes => ({
  codice: "P", descrizione: "Prodotto", lotto_ordine: 10,
  qualita_previsione: "OSSERVABILE", anomalie: [],
  quantita_calcolata_3_1: 30, ...changes,
});

test("segnala omissioni e accelerazioni senza modificare la bozza", () => {
  const draft = [{ codice: "P", qta_da_ordinare: 0 }];
  const comparison = { rows: [row({ andamento_vendite: {
    NEGOZIO: { accelerating: true, last_7_days: 14, previous_21_days: 3 },
  } })] };
  const alerts = reviewOrder(comparison, draft);
  expect(alerts).toHaveLength(1);
  expect(alerts[0].reasons.join(" ")).toContain("accelerazione");
  expect(alerts[0].reasons.join(" ")).toContain("sfuggiti");
  expect(draft[0].qta_da_ordinare).toBe(0);
});

test("non usa una quantità calcolata da dati incerti come consiglio d'ordine", () => {
  const alerts = reviewOrder({ rows: [row({
    qualita_previsione: "DATI_AMBIGUI", anomalie: ["CSV_SENZA_EVENT_KEY"],
    andamento_vendite: { NEGOZIO: { accelerating: true, last_7_days: 14, previous_21_days: 0 } },
  })] }, []);
  expect(alerts).toHaveLength(1);
  expect(alerts[0].reliable).toBe(false);
  expect(alerts[0].reasons.join(" ")).toContain("verifica vendite e scorte");
  expect(alerts[0].reasons.join(" ")).not.toContain("ne calcola 30");
});

test("sospende il confronto delle quantità se la qualità globale è parziale", () => {
  const alerts = reviewOrder({ rows: [row({})] }, [], "DATI_PARZIALI");
  expect(alerts).toHaveLength(1);
  expect(alerts[0].reliable).toBe(false);
  expect(alerts[0].reasons.join(" ")).not.toContain("ne calcola 30");
});

test("con calendario incompleto segnala l'andamento ma non le quantità", () => {
  const alerts = reviewOrder({ rows: [row({ andamento_vendite: { NEGOZIO: {
    accelerating: true, last_7_days: 14, previous_21_days: 3,
  } } })] }, [], "DATI_AFFIDABILI", false);
  expect(alerts).toHaveLength(1);
  expect(alerts[0].reasons.join(" ")).toContain("accelerazione");
  expect(alerts[0].reasons.join(" ")).not.toContain("ne calcola 30");
});

test("porta in cima il rischio prima della fornitura", () => {
  const alerts = reviewOrder({ rows: [
    row({ codice: "A", quantita_calcolata_3_1: 0 }),
    row({ codice: "B", quantita_calcolata_3_1: 0,
      rischio_prima_arrivo_pendente: true,
      data_rischio_esaurimento: "2027-01-03", data_prossima_consegna: "2027-01-05" }),
  ] }, []);
  expect(alerts).toHaveLength(1);
  expect(alerts[0].codice).toBe("B");
  expect(alerts[0].priority).toBe(3);
});
