import { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../components/Layout", () => ({ children, title }) => (
  <main><h1>{title}</h1>{children}</main>
));

jest.mock("../lib/api", () => ({
  API: "/api",
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), put: jest.fn() },
  apiErrorMessage: (_error, fallback) => fallback,
}));

jest.mock("sonner", () => ({
  toast: { success: jest.fn(), error: jest.fn() },
}));

import AutoOrder from "./AutoOrder";
import { api } from "../lib/api";
import { toast } from "sonner";

const excludedProduct = {
  codice: "AMMS100",
  descrizione: "Prodotto manuale test",
  categoria: "SIGARETTE",
  stato: "NESSUN ORDINE",
  motivo: "COPERTURA SUFFICIENTE",
  anomalia: false,
  prezzo: 5,
  lotto_ordine: 10,
  qta_da_ordinare: 0,
  totale: 0,
  giacenza_negozio: 20,
  giacenza_vending: 2,
  magazzino_reale_lordo: 20,
  venduti_vending: 0,
  venduto_breve: 1,
  venduto_lungo: 2,
  domanda_gg: 0.1,
  copertura_gg: 200,
  target_scorta: 2,
};

const automaticProduct = {
  ...excludedProduct,
  codice: "AUTO1",
  descrizione: "Prodotto automatico",
  stato: "ORDINA ORA",
  lotto_ordine: 1,
  motivo: "COPERTURA 2gg < 7gg",
  qta_da_ordinare: 5,
  totale: 25,
  venduti_vending: 3,
  copertura_negozio_gg: 4,
  copertura_vending_gg: 6,
};
const otherCategoryProduct = {
  ...automaticProduct,
  codice: "ALTRO1",
  descrizione: "Prodotto altra categoria",
  categoria: "ACCESSORI",
  qta_da_ordinare: 3,
  totale: 15,
};

const response = {
  righe: [automaticProduct],
  esclusi: [excludedProduct],
  snapshot_key: "snapshot-1",
  riepilogo_stati: { "ORDINA ORA": 1, "NESSUN ORDINE": 1 },
  parametri: { GIORNI_COPERTURA_MIN: 7, GIORNI_COPERTURA_TARGET: 14 },
  finestra_breve_gg: 10,
  finestra_lunga_gg: 30,
  peso_breve: 0.7,
  peso_lungo: 0.3,
  fattore_sicurezza: 1.15,
  data_riferimento_domanda: "2026-10-20",
  giorni_ritardo_dati: 0,
};

let container;
let root;

const write = async (input, value) => {
  await act(async () => {
    const setInputValue = Object.getOwnPropertyDescriptor(
      window.HTMLInputElement.prototype,
      "value",
    ).set;
    setInputValue.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
};

beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  api.get.mockResolvedValue({ data: response });
  api.post.mockResolvedValue({ data: { ordinati: 2, duplicate: false } });
  api.put.mockResolvedValue({ data: { nome: "GIORNI_COPERTURA_TARGET", valore: 21 } });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<AutoOrder />));
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  jest.clearAllMocks();
  delete global.IS_REACT_ACT_ENVIRONMENT;
});

const needSimulation = days => ({
  mode: "SIMULAZIONE_SOLA_LETTURA", giorni: days,
  forecast_start: "2026-12-24", forecast_end: "2026-12-30",
  summary: { products: 1, demand_shop: 7, demand_vending: 3,
    unmet_shop: 2, unmet_vending: 1, products_at_risk: 1 },
  rows: [{ codice: "AUTO1", descrizione: "Prodotto automatico",
    giacenza_negozio: 5, giacenza_vending: 2,
    totals: { demand_shop: 7, demand_vending: 3, unmet_shop: 2, unmet_vending: 1 },
    stockout_shop_date: "2026-12-29", stockout_vending_date: "2026-12-30",
    quality: { shop: "SPARSE", vending: "AVAILABILITY_UNVERIFIED" },
    availability_coverage: { shop_known_days: 10, vending_known_days: 3, history_days: 30 },
    daily: [{ date: "2026-12-24", demand_shop: 1, demand_vending: 0.5,
      receipt_shop: 0, stock_shop_end: 4, stock_vending_end: 1.5,
      unmet_shop: 0, unmet_vending: 0 }],
  }], notes: ["La consegna ha un giorno, non un'ora nota."],
});

test("porta in evidenza una possibile svista senza cambiare la bozza", async () => {
  const secondOpinion = {
    mode: "CONFRONTO_SENZA_CONFERMA", operational_ready: false,
    operational_blockers: ["Prova operativa ancora necessaria"],
    native_history_days: 90, summary: {},
    rows: [{ codice: "AMMS100", descrizione: "Prodotto manuale test",
      lotto_ordine: 10, quantita_2: 0, quantita_calcolata_3_1: 30,
      quantita_ordinabile_3_1: 30, qualita_previsione: "OSSERVABILE",
      anomalie: [], andamento_vendite: { NEGOZIO: {
        accelerating: true, last_7_days: 14, previous_21_days: 3,
      } } }],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order" ? {
    ...response, parametri: { ...response.parametri, AUTO_ORDER_LEAD_TIME_GG: 2, AUTO_ORDER_REVIEW_PERIOD_GG: 7 },
  }
    : url === "/auto-order/confronto" ? secondOpinion
      : url === "/auto-order/forniture" ? [] : null }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  const alert = container.querySelector('[data-testid="ao-review-AMMS100"]');
  expect(alert.textContent).toContain("Vendite negozio in accelerazione");
  expect(alert.textContent).toContain("La bozza contiene 0 pezzi");
  expect(container.querySelector('[data-testid="ao-row-AUTO1"]')).not.toBeNull();
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const submit = [...container.querySelectorAll("button")].find(button => button.textContent === "Crea ordine fornitore");
  expect(container.querySelector('[data-testid="ao-review-confirmation"]').textContent).toContain("AMMS100");
  expect(submit.disabled).toBe(true);
  await act(async () => container.querySelector('[data-testid="ao-acknowledge-review"]').click());
  expect(submit.disabled).toBe(false);
  expect(api.post).not.toHaveBeenCalled();
});

test("simula il periodo scelto senza modificare bozza o parametri", async () => {
  api.get.mockImplementation(url => Promise.resolve({ data: url.startsWith("/auto-order/fabbisogno?")
    ? needSimulation(Number(new URLSearchParams(url.split("?")[1]).get("giorni")))
    : url === "/auto-order" ? response : url === "/auto-order/forniture" ? [] : null }));
  const selector = container.querySelector('[data-testid="ao-need-days"]');
  expect(selector.value).toBe("7");
  await act(async () => container.querySelector('[data-testid="ao-need-simulate"]').click());
  expect(api.get).toHaveBeenCalledWith("/auto-order/fabbisogno?giorni=7", { timeout: 90000 });
  expect(container.querySelector('[data-testid="ao-need-result"]').textContent).toContain("Pezzi che potrebbero mancare in negozio");
  expect(container.querySelector('[data-testid="ao-need-row-AUTO1"]').textContent).toContain("Scorta attuale: negozio 5, distributore 2");
  await act(async () => container.querySelector('[data-testid="ao-need-row-AUTO1"] button').click());
  expect(container.querySelector('[data-testid="ao-need-daily-AUTO1"]').textContent).toContain("24/12/2026");
  expect(container.querySelector('[data-testid="ao-need-daily-AUTO1"]').textContent).toContain("poche vendite: stima meno sicura");
  expect(container.querySelector('[data-testid="ao-need-daily-AUTO1"]').textContent).toContain("alcune scorte passate non sono note");
  await write(container.querySelector('[data-testid="ao-need-search"]'), "articolo assente");
  expect(container.querySelector('[data-testid="ao-need-row-AUTO1"]')).toBeNull();
  await write(container.querySelector('[data-testid="ao-need-search"]'), "AUTO1");
  expect(container.querySelector('[data-testid="ao-need-row-AUTO1"]')).not.toBeNull();
  for (const days of [14, 30]) {
    await act(async () => { selector.value = String(days); selector.dispatchEvent(new Event("change", { bubbles: true })); });
    expect(container.querySelector('[data-testid="ao-need-result"]')).toBeNull();
    await act(async () => container.querySelector('[data-testid="ao-need-simulate"]').click());
    expect(api.get).toHaveBeenCalledWith(`/auto-order/fabbisogno?giorni=${days}`, { timeout: 90000 });
  }
  expect(api.put).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  expect(container.querySelector('[data-testid="ao-coverage-days"]').value).toBe("14");
  expect(container.querySelector('[data-testid="ao-row-AUTO1"]')).not.toBeNull();
});

test("spiega il totale del periodo e mostra solo pezzi interi nel riepilogo e nei giorni", async () => {
  const estimate = needSimulation(7);
  estimate.summary.demand_shop = 18.94;
  estimate.summary.unmet_vending = 0.3;
  estimate.rows[0].totals.demand_shop = 18.94;
  estimate.rows[0].totals.demand_vending = 22.5;
  estimate.rows[0].totals.unmet_vending = 0.3;
  estimate.rows[0].daily[0].demand_shop = 2.55;
  api.get.mockImplementation(url => Promise.resolve({ data: url.startsWith("/auto-order/fabbisogno?")
    ? estimate : url === "/auto-order" ? response : [] }));
  await act(async () => container.querySelector('[data-testid="ao-need-simulate"]').click());
  const result = container.querySelector('[data-testid="ao-need-result"]');
  expect(result.textContent).toContain("Totale stimato per tutti i 7 giorni");
  const product = container.querySelector('[data-testid="ao-need-row-AUTO1"]');
  expect(product.textContent).toContain("Totale stimato nei 7 giorni: circa 19 pezzi in negozio e circa 23 pezzi nel distributore");
  expect(product.textContent).toContain("meno di un pezzo nel distributore");
  expect(product.textContent).toContain("Prima possibile mancanza: in negozio il 29/12/2026");
  await act(async () => product.querySelector("button").click());
  expect(product.textContent).toContain("ogni riga riguarda un solo giorno");
  expect(product.querySelector("tbody").textContent).toContain("3");
  expect(product.querySelector("tbody").textContent).not.toContain("2,55");
  expect(product.querySelector("details").textContent).toContain("30 giorni passati");
});

test("nasconde la simulazione precedente quando cambia una fornitura e richiede un nuovo calcolo", async () => {
  const batch = { batch_key: "batch-1", stato: "INVIATO", version: 1,
    data_consegna_prevista: "2026-12-25", righe: [] };
  api.get.mockImplementation(url => Promise.resolve({ data: url.startsWith("/auto-order/fabbisogno?")
    ? needSimulation(7) : url === "/auto-order" ? response
      : url === "/auto-order/forniture" ? [batch] : null }));
  api.patch.mockResolvedValue({ data: { ...batch, version: 2, data_consegna_prevista: "2027-01-01" } });
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  await act(async () => container.querySelector('[data-testid="ao-need-simulate"]').click());
  expect(container.querySelector('[data-testid="ao-need-result"]')).not.toBeNull();
  const date = container.querySelector('input[aria-label="Arrivo previsto batch-1"]');
  await write(date, "2027-01-01");
  const update = [...container.querySelectorAll("button")].find(button => button.textContent === "Salva previsione");
  expect(update).not.toBeNull();
  await act(async () => update.click());
  expect(container.querySelector('[data-testid="ao-need-result"]')).toBeNull();
});

test("mostra le misure separate nei dettagli del prodotto", async () => {
  const row = container.querySelector('[data-testid="ao-row-AUTO1"]');
  await act(async () => row.querySelector(".ao-details-toggle").click());
  const details = container.querySelector(".ao-detail-row").textContent;
  expect(details).toContain("Vendite vending 3");
  expect(details).toContain("Copertura negozio 4 gg");
  expect(details).toContain("Copertura vending 6 gg");
});

test("segnala il fallimento della lettura forniture senza attribuirgli un calcolo errato", async () => {
  api.get.mockImplementation(url => url === "/auto-order/forniture"
    ? Promise.reject(new Error("unavailable"))
    : Promise.resolve({ data: url === "/auto-order" ? response : null }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  expect(container.querySelector('[data-testid="ao-supplies-error"]')).not.toBeNull();
  expect(container.querySelector('[data-testid="ao-row-AUTO1"]')).not.toBeNull();
});

test("presenta il ciclo operativo senza import Excel obbligatorio", () => {
  expect(container.textContent).toContain("Registra le vendite in negozio");
  expect(container.textContent).toContain("Collega la ricezione all’ordine");
  expect(container.textContent).not.toContain("Import Excel");
  expect(container.querySelector('[data-testid="ao-pdf"]')).not.toBeNull();
  expect(container.querySelector('[data-testid="ao-excel"]')).not.toBeNull();
});

test("spiega il periodo dopo la consegna e lo salva prima del ricalcolo", async () => {
  expect(container.textContent).toContain("Quanti giorni vuoi coprire dopo la consegna?");
  const input = container.querySelector('[data-testid="ao-coverage-days"]');
  await write(input, "21");
  await act(async () => container.querySelector('[data-testid="ao-save-coverage"]').click());
  expect(api.put).toHaveBeenCalledWith("/parametri/GIORNI_COPERTURA_TARGET", { valore: 21 });
  expect(api.get.mock.calls.filter(([url]) => url === "/auto-order").length).toBe(2);
});

test("non annuncia proposte ricalcolate quando il periodo è salvato ma il calcolo fallisce", async () => {
  api.get.mockImplementation(url => url === "/auto-order"
    ? Promise.reject(new Error("unavailable")) : Promise.resolve({ data: [] }));
  await write(container.querySelector('[data-testid="ao-coverage-days"]'), "21");
  await act(async () => container.querySelector('[data-testid="ao-save-coverage"]').click());
  expect(api.put).toHaveBeenCalledWith("/parametri/GIORNI_COPERTURA_TARGET", { valore: 21 });
  expect(toast.success).not.toHaveBeenCalledWith(expect.stringContaining("Proposte ricalcolate"));
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("salvato, ma il ricalcolo"));
  expect(container.querySelector('[data-testid="ao-conferma"]').disabled).toBe(true);
  expect(container.querySelector('[data-testid="ao-pdf"]').disabled).toBe(true);
});

test("scarta la data di consegna locale quando cambia la versione della fornitura", async () => {
  let batch = { batch_key: "order-key", stato: "CREATO", version: 1,
    data_consegna_prevista: "2026-12-12", righe: [] };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order" ? response
    : url === "/auto-order/forniture" ? [batch] : null }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  const date = container.querySelector('input[aria-label="Arrivo previsto order-key"]');
  await write(date, "2026-12-14");
  expect(date.value).toBe("2026-12-14");
  batch = { ...batch, version: 2, data_consegna_prevista: "2026-12-16" };
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  const updatedDate = container.querySelector('input[aria-label="Arrivo previsto order-key"]');
  const save = [...container.querySelectorAll("button")].find(button => button.textContent === "Salva previsione");
  expect(updatedDate.value).toBe("2026-12-16");
  expect(save.disabled).toBe(true);
  await write(updatedDate, "2026-12-18");
  api.patch.mockResolvedValue({ data: { ...batch, version: 3, data_consegna_prevista: "2026-12-18" } });
  await act(async () => save.click());
  expect(api.patch).toHaveBeenCalledWith("/auto-order/forniture/order-key", {
    version: 2, data_consegna_prevista: "2026-12-18",
  });
});

test("mostra il confronto 3.0 in sola lettura senza sostituire la conferma 2.0", async () => {
  const comparison = {
    mode: "CONFRONTO_SENZA_CONFERMA", native_history_days: 60,
    summary: { stockout_risk: 1, supplementary_orders: 1, already_on_order: 1,
      vending_refills: 0, pieces_2: 5, pieces_3: 3, pieces_3_calculated: 3,
      pieces_3_blocked: 0, insufficient_data: 0,
      known_purchase_cost: 9, missing_purchase_costs: 0 },
    rows: [{ codice: "AUTO1", descrizione: "Prodotto automatico", quantita_2: 5,
      quantita_suggerita: 3, quantita_calcolata_3_1: 3,
      quantita_ordinabile_3_1: 3, motivi_blocco_3_1: [], metodo_previsione: "BASELINE 10/30",
      motivazione: "Stock fisico 10; arrivi 20; fabbisogno netto 3.",
      domanda_negozio_gg: 1, domanda_vending_gg: 0, scorta_sicurezza: 1,
      inventory_position: 30, planned_vending_transfer: 0,
      qualita_previsione: "OSSERVABILE", classe_rotazione: "NORMAL MOVER",
      metodo_negozio: "BASELINE 10/30", metodo_vending: "BASELINE 10/30" }],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order/confronto" ? comparison
    : url === "/auto-order" ? response : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  expect(container.textContent).toContain("Previsione e pianificazione");
  expect(container.querySelector('[data-testid="ao-comparison-AUTO1"]').textContent)
    .toContain("2.0 5 / 3.1 calcolata 3 / ordinabile 3");
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const confirm = [...container.querySelectorAll("button")].find(button => button.textContent === "Crea ordine fornitore");
  await act(async () => confirm.click());
  expect(api.post).toHaveBeenCalledWith("/auto-order/conferma", expect.objectContaining({
    righe: [{ codice: "AUTO1", quantita: 5 }],
  }));
});

test("evidenzia fuori dal pannello il rischio prima della fornitura rinviata", async () => {
  const comparison = {
    mode: "CONFRONTO_SENZA_CONFERMA", native_history_days: 90,
    summary: { stockout_risk: 1, pieces_2: 0, pieces_3: 0 },
    rows: [{ codice: "P", descrizione: "Prodotto in ritardo",
      quantita_2: 0, quantita_suggerita: 0, metodo_previsione: "BASELINE 10/30",
      rischio_prima_arrivo_pendente: true, ordine_ordinario_troppo_tardi: true,
      data_rischio_esaurimento: "2026-11-06", data_prossima_consegna: "2026-11-13",
      motivazione: "Controllo urgente", qualita_previsione: "OSSERVABILE",
      domanda_negozio_gg: 1, domanda_vending_gg: 0, scorta_sicurezza: 0,
      inventory_position: 20, planned_vending_transfer: 0 }],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order/confronto" ? comparison
    : url === "/auto-order" ? response : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  const alert = container.querySelector('[data-testid="ao-urgent-delivery-risk"]');
  expect(alert).not.toBeNull();
  expect(alert.textContent).toContain("06/11/2026");
  expect(alert.textContent).toContain("13/11/2026");
  expect(alert.textContent).toContain("Un nuovo ordine ordinario arriverebbe dopo la data di rischio.");
  expect(container.querySelector('[data-testid="ao-toggle-planning"]').getAttribute("aria-expanded")).toBe("false");
});

test("nasconde il rischio obsoleto dopo la modifica della data fino al ricalcolo", async () => {
  const batch = { batch_key: "order-key", stato: "INVIATO", version: 1,
    data_consegna_prevista: "2026-11-13", righe: [] };
  const comparison = {
    mode: "CONFRONTO_SENZA_CONFERMA", native_history_days: 90,
    summary: { stockout_risk: 1, pieces_2: 0, pieces_3: 0 },
    rows: [{ codice: "P", descrizione: "Prodotto in ritardo",
      quantita_2: 0, quantita_suggerita: 0, metodo_previsione: "BASELINE 10/30",
      rischio_prima_arrivo_pendente: true,
      data_rischio_esaurimento: "2026-11-06", data_prossima_consegna: "2026-11-13" }],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order/confronto" ? comparison
    : url === "/auto-order/forniture" ? [batch] : url === "/auto-order" ? response : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  expect(container.querySelector('[data-testid="ao-urgent-delivery-risk"]')).not.toBeNull();
  await act(async () => container.querySelector('[data-testid="ao-toggle-planning"]').click());
  expect(container.querySelector('[data-testid="ao-comparison-P"]')).not.toBeNull();
  const date = container.querySelector('input[aria-label="Arrivo previsto order-key"]');
  await write(date, "2026-11-20");
  api.patch.mockResolvedValue({ data: { ...batch, version: 2, data_consegna_prevista: "2026-11-20" } });
  const save = [...container.querySelectorAll("button")].find(button => button.textContent === "Salva previsione");
  await act(async () => save.click());
  expect(container.querySelector('[data-testid="ao-urgent-delivery-risk"]')).toBeNull();
  expect(container.querySelector('[data-testid="ao-comparison-P"]')).toBeNull();
  expect(container.textContent).toContain("Dati di pianificazione modificati: ricalcola Auto-Order");
});

test("mostra fabbisogno calcolato e blocco CSV senza confondere zero con scorta sufficiente", async () => {
  const comparison = {
    mode: "CONFRONTO_SENZA_CONFERMA",
    operational_ready: false, operational_blockers: ["Vendite CSV da verificare"],
    native_history_days: 90,
    summary: { pieces_2: 70, pieces_3: 0, pieces_3_calculated: 60,
      pieces_3_blocked: 60, products_3_blocked: 1 },
    rows: [{ codice: "AUTO1", descrizione: "Prodotto automatico", quantita_2: 70,
      quantita_suggerita: 0, quantita_calcolata_3_1: 60,
      quantita_ordinabile_3_1: 0, motivi_blocco_3_1: ["CSV_SENZA_EVENT_KEY"],
      metodo_previsione: "BASELINE 10/30", motivazione: "Fabbisogno netto 56; lotto 10.",
      domanda_negozio_gg: 2, domanda_vending_gg: 1, scorta_sicurezza: 5,
      inventory_position: 0, planned_vending_transfer: 0,
      qualita_previsione: "DATI_AMBIGUI", classe_rotazione: "FAST MOVER",
      metodo_negozio: "BASELINE 10/30", metodo_vending: "BASELINE 10/30" }],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order/confronto" ? comparison
    : url === "/auto-order" ? response : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  const detail = container.querySelector('[data-testid="ao-comparison-AUTO1"]');
  expect(detail.textContent).toContain("2.0 70 / 3.1 calcolata 60 / ordinabile 0");
  expect(detail.textContent).toContain("Motivi blocco 3.1: CSV_SENZA_EVENT_KEY");
  expect(container.textContent).toContain("3.1 sospesa dai controlli 60 · 1 articolo");
  expect(container.querySelector('[data-testid="ao-use-3-1"]').disabled).toBe(true);
});

test("permette una riga integrativa datata e blocca quantità oltre il fabbisogno", async () => {
  const supplementary = { ...automaticProduct, codice: "SUP1", descrizione: "Integrativo",
    quantita_in_arrivo: 20, quantita_senza_data: 0, quantita_integrativa_massima: 30,
    lotto_ordine: 10, qta_da_ordinare: 30 };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order" ? {
    ...response, righe: [supplementary], esclusi: [],
  } : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  expect(container.querySelector('[data-testid="ao-row-SUP1"]')).not.toBeNull();
  await write(container.querySelector('[data-testid="ao-quantity-SUP1"]'), "40");
  expect(container.querySelector('[data-testid="ao-conferma"]').disabled).toBe(true);
  await write(container.querySelector('[data-testid="ao-quantity-SUP1"]'), "30");
  expect(container.querySelector('[data-testid="ao-conferma"]').disabled).toBe(false);
});

test("cerca un prodotto per descrizione e lo aggiunge alla bozza con il lotto corretto", async () => {
  const search = container.querySelector('[data-testid="ao-add-product"]');
  await write(search, "manuale test");

  const result = container.querySelector('[data-testid="ao-product-result-AMMS100"]');
  expect(result).not.toBeNull();
  expect(result.textContent).toContain("Prodotto manuale test");
  expect(result.textContent).toContain("lotto 10");

  await act(async () => result.click());
  expect(search.value).toContain("AMMS100");
  expect(container.querySelector('[data-testid="ao-add-product-btn"]').disabled).toBe(false);

  await act(async () => container.querySelector('[data-testid="ao-add-product-btn"]').click());

  expect(search.value).toBe("");
  expect(container.querySelector('[data-testid="ao-row-AMMS100"]')).not.toBeNull();
  expect(container.querySelector('[data-testid="ao-quantity-AMMS100"]').value).toBe("10");
  expect(container.querySelector('[data-testid="ao-row-AMMS100"]').textContent).toContain("AGGIUNTO MANUALMENTE");
});

test("premendo Invio seleziona il risultato e poi lo aggiunge", async () => {
  const search = container.querySelector('[data-testid="ao-add-product"]');
  await write(search, "AMMS100");

  await act(async () => search.dispatchEvent(new KeyboardEvent("keydown", {
    key: "Enter",
    bubbles: true,
  })));
  expect(container.querySelector('[data-testid="ao-manual-quantity"]').value).toBe("10");
  await act(async () => search.dispatchEvent(new KeyboardEvent("keydown", {
    key: "Enter",
    bubbles: true,
  })));

  expect(container.querySelector('[data-testid="ao-row-AMMS100"]')).not.toBeNull();
  expect(container.querySelector('[data-testid="ao-quantity-AMMS100"]').value).toBe("10");

  await write(search, "AMMS100");
  expect(container.querySelector('[data-testid="ao-product-result-AMMS100"]').disabled).toBe(true);
  expect(container.querySelector('[data-testid="ao-product-result-AMMS100"]').textContent).toContain("già nella bozza");
});

test("mostra ma blocca un articolo con fornitura da verificare", async () => {
  const search = container.querySelector('[data-testid="ao-add-product"]');
  await act(async () => {
    api.get.mockResolvedValueOnce({ data: {
      ...response,
      esclusi: [{ ...excludedProduct, codice: "PENDING", descrizione: "Fornitura da verificare", stato: "CONTROLLO MANUALE", quantita_senza_data: 10 }],
    } });
    container.querySelector('[data-testid="ao-refresh"]').click();
  });
  await write(search, "Fornitura da verificare");
  expect(container.querySelector('[data-testid="ao-product-result-PENDING"]').disabled).toBe(true);
  expect(container.querySelector('[data-testid="ao-product-result-PENDING"]').textContent).toContain("COPERTURA SUFFICIENTE");
});

test("Ricalcola chiede prima di sostituire una bozza modificata", async () => {
  await act(async () => container.querySelector('[data-testid="ao-remove-AUTO1"]').click());
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(false);
  const calls = api.get.mock.calls.length;
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  expect(confirm).toHaveBeenCalled();
  expect(api.get.mock.calls.length).toBe(calls);
  confirm.mockRestore();
});

test("le categorie escluse non entrano nella conferma e si possono ripristinare", async () => {
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order" ? {
    ...response, righe: [automaticProduct, otherCategoryProduct],
  } : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  const category = container.querySelector('[data-testid="ao-category-ACCESSORI"]');
  await act(async () => category.click());
  expect(category.getAttribute("aria-pressed")).toBe("false");
  expect(container.querySelector('[data-testid="ao-row-ALTRO1"]')).toBeNull();
  const prompt = jest.spyOn(window, "prompt").mockReturnValue("Fornitore");
  const open = jest.spyOn(window, "open").mockImplementation(() => null);
  await act(async () => container.querySelector('[data-testid="ao-pdf"]').click());
  const exportUrl = new URL(open.mock.calls[0][0], "https://example.test");
  expect(JSON.parse(exportUrl.searchParams.get("selezione"))).toEqual([{ codice: "AUTO1", quantita: 5 }]);
  open.mockRestore();
  prompt.mockRestore();
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const confirm = [...container.querySelectorAll("button")].find(button => button.textContent === "Crea ordine fornitore");
  await act(async () => confirm.click());
  expect(api.post).toHaveBeenCalledWith("/auto-order/conferma", expect.objectContaining({
    righe: [{ codice: "AUTO1", quantita: 5 }],
  }));
  await act(async () => category.click());
  expect(container.querySelector('[data-testid="ao-row-ALTRO1"]')).not.toBeNull();
});

test("richiede un nuovo consenso ai dati parziali dopo un nuovo snapshot", async () => {
  let proposal = { ...response, data_quality: "DATI_PARZIALI" };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order" ? proposal : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const consent = container.querySelector('.fixed input[type="checkbox"]');
  await act(async () => consent.click());
  await write(container.querySelector('[data-testid="ao-partial-reason"]'), "Fonti verificate manualmente");
  expect(consent.checked).toBe(true);
  await act(async () => [...container.querySelectorAll("button")].find(button => button.textContent === "Annulla").click());
  proposal = { ...proposal, snapshot_key: "snapshot-2" };
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  expect(container.querySelector('.fixed input[type="checkbox"]').checked).toBe(false);
  expect(container.querySelector('[data-testid="ao-partial-reason"]').value).toBe("");
  expect([...container.querySelectorAll("button")].find(button => button.textContent === "Crea ordine fornitore").disabled).toBe(true);
});

test("offre ordinamento mobile e intestazioni azionabili da tastiera", async () => {
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order"
    ? { ...response, righe: [automaticProduct, otherCategoryProduct] } : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  const sortField = container.querySelector('[data-testid="ao-sort-field"]');
  expect(sortField.tagName).toBe("SELECT");
  const selectValue = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, "value").set;
  await act(async () => {
    selectValue.call(sortField, "descrizione");
    sortField.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect([...container.querySelectorAll('tr[data-testid^="ao-row-"]')][0].dataset.testid).toBe("ao-row-ALTRO1");
  await act(async () => container.querySelector('[data-testid="ao-sort-direction"]').click());
  expect([...container.querySelectorAll('tr[data-testid^="ao-row-"]')][0].dataset.testid).toBe("ao-row-AUTO1");
  const header = container.querySelector('[data-testid="th-descrizione"]');
  const button = header.querySelector('button[type="button"]');
  button.focus();
  expect(document.activeElement).toBe(button);
  await act(async () => button.click());
  expect(header.getAttribute("aria-sort")).toBe("ascending");
});

test("annullare il nome fornitore interrompe l'export", async () => {
  const prompt = jest.spyOn(window, "prompt").mockReturnValue(null);
  const open = jest.spyOn(window, "open").mockImplementation(() => null);
  await act(async () => container.querySelector('[data-testid="ao-pdf"]').click());
  expect(open).not.toHaveBeenCalled();
  open.mockRestore();
  prompt.mockRestore();
});

test("un prodotto con giacenza positiva si aggiunge con la quantità scelta", async () => {
  const search = container.querySelector('[data-testid="ao-add-product"]');
  await write(search, "AMMS100");
  await act(async () => container.querySelector('[data-testid="ao-product-result-AMMS100"]').click());
  await write(container.querySelector('[data-testid="ao-manual-quantity"]'), "30");
  await act(async () => container.querySelector('[data-testid="ao-add-product-btn"]').click());
  expect(container.querySelector('[data-testid="ao-quantity-AMMS100"]').value).toBe("30");
  expect(container.querySelector('[data-testid="ao-row-AMMS100"]').textContent).toContain("AGGIUNTO MANUALMENTE");
});

test("un articolo da controllare senza anomalie né forniture resta aggiungibile", async () => {
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order" ? {
    ...response,
    esclusi: [{ ...excludedProduct, stato: "CONTROLLO MANUALE", giacenza_negozio: 40 }],
  } : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  await write(container.querySelector('[data-testid="ao-add-product"]'), "AMMS100");
  const result = container.querySelector('[data-testid="ao-product-result-AMMS100"]');
  expect(result.disabled).toBe(false);
  await act(async () => result.click());
  await act(async () => container.querySelector('[data-testid="ao-add-product-btn"]').click());
  expect(container.querySelector('[data-testid="ao-row-AMMS100"]')).not.toBeNull();
});

test("una quantità frazionaria blocca la conferma senza arrotondamenti silenziosi", async () => {
  await write(container.querySelector('[data-testid="ao-quantity-AUTO1"]'), "1.5");
  expect(container.querySelector('[data-testid="ao-quantity-AUTO1"]').value).toBe("1.5");
  expect(container.querySelector('[data-testid="ao-conferma"]').disabled).toBe(true);
  expect(container.querySelector('[role="alert"]').textContent).toContain("Quantità non valide");
});

test("3.1 chiede conferma delle quantità superiori e invia la deroga al salvataggio", async () => {
  const forecast = {
    mode: "CONFRONTO_SENZA_CONFERMA", operational_ready: true,
    policy_snapshot_key: "snapshot-excess", native_history_days: 90,
    summary: { stockout_risk: 0, supplementary_orders: 0, already_on_order: 0, vending_refills: 0 },
    rows: [{ codice: "AUTO1", quantita_suggerita: 10, qualita_previsione: "OSSERVABILE", anomalie: [] }],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order/confronto" ? forecast : url === "/auto-order" ? response : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  await act(async () => container.querySelector('[data-testid="ao-use-3-1"]').click());
  await write(container.querySelector('[data-testid="ao-quantity-AUTO1"]'), "12");
  expect(container.querySelector('[data-testid="ao-conferma"]').disabled).toBe(false);
  expect(container.textContent).toContain("quantità superiori alla proposta 3.1");
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const submit = [...container.querySelectorAll("button")].find(button => button.textContent === "Crea ordine fornitore");
  expect(submit.disabled).toBe(true);
  expect(container.textContent).toContain("10 → 12");
  await act(async () => container.querySelector('[data-testid="ao-acknowledge-excess"]').click());
  expect(submit.disabled).toBe(false);
  await act(async () => submit.click());
  expect(api.post).toHaveBeenCalledWith("/auto-order/conferma", expect.objectContaining({
    conferma_quantita_superiori: true,
    righe: [{ codice: "AUTO1", quantita: 12 }],
  }));
});

test("3.1 non segnala come errore una proposta valida oltre il limite 2.0 e permette aggiunte manuali", async () => {
  const forecast = {
    mode: "CONFRONTO_SENZA_CONFERMA", operational_ready: true,
    policy_snapshot_key: "snapshot-manual", native_history_days: 90,
    summary: { pieces_2: 5, pieces_3: 20 },
    rows: [
      { codice: "AUTO1", quantita_suggerita: 20, qualita_previsione: "OSSERVABILE", anomalie: [] },
      { codice: "AMMS100", quantita_suggerita: 0, qualita_previsione: "OSSERVABILE", anomalie: [] },
    ],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order/confronto" ? forecast : url === "/auto-order" ? {
    ...response, righe: [{ ...automaticProduct, lotto_ordine: 10, quantita_integrativa_massima: 10 }],
  } : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  expect(container.querySelector('[data-testid="ao-toggle-planning"]').getAttribute("aria-expanded")).toBe("false");
  expect(document.getElementById("ao-planning-content").hidden).toBe(true);
  await act(async () => container.querySelector('[data-testid="ao-toggle-planning"]').click());
  expect(document.getElementById("ao-planning-content").hidden).toBe(false);
  await act(async () => container.querySelector('[data-testid="ao-use-3-1"]').click());
  expect(container.querySelector('[data-testid="ao-quantity-AUTO1"]').value).toBe("20");
  expect(container.querySelector('[role="alert"]')).toBeNull();
  expect(container.querySelector('[data-testid="ao-conferma"]').disabled).toBe(false);

  await write(container.querySelector('[data-testid="ao-add-product"]'), "AMMS100");
  const result = container.querySelector('[data-testid="ao-product-result-AMMS100"]');
  expect(result.disabled).toBe(false);
  await act(async () => result.click());
  await act(async () => container.querySelector('[data-testid="ao-add-product-btn"]').click());
  expect(container.querySelector('[data-testid="ao-quantity-AMMS100"]').value).toBe("10");
  expect(container.querySelector('[role="alert"]')).toBeNull();
  const prompt = jest.spyOn(window, "prompt").mockReturnValue("Fornitore test");
  const open = jest.spyOn(window, "open").mockImplementation(() => null);
  await act(async () => container.querySelector('[data-testid="ao-pdf"]').click());
  expect(JSON.parse(new URL(open.mock.calls[0][0], "https://example.test").searchParams.get("selezione")))
    .toContainEqual({ codice: "AMMS100", quantita: 10, aggiunto_manualmente: true });
  prompt.mockRestore();
  open.mockRestore();
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const confirm = [...container.querySelectorAll("button")].find(button => button.textContent === "Crea ordine fornitore");
  await act(async () => confirm.click());
  expect(api.post).toHaveBeenCalledWith("/auto-order/conferma", expect.objectContaining({
    righe: [{ codice: "AUTO1", quantita: 20 }, { codice: "AMMS100", quantita: 10, aggiunto_manualmente: true }],
  }));
});

test("la conferma invia lo snapshot usato per la proposta", async () => {
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const confirm = [...container.querySelectorAll("button")].find(button => button.textContent === "Crea ordine fornitore");
  await act(async () => confirm.click());
  expect(api.post).toHaveBeenCalledWith("/auto-order/conferma", expect.objectContaining({
    snapshot_key: "snapshot-1",
    righe: [{ codice: "AUTO1", quantita: 5 }],
  }));
});

test("mostra il carico esistente e richiede conferma delle differenze prima di collegarlo", async () => {
  const batch = { batch_key: "order-key", stato: "CREATO", version: 0, righe: [{ codice: "A", quantita: 10 }] };
  const receipt = { ricezione_id: "receipt-1", data: "2026-11-06T00:00:00.000Z", file_sorgente: "ordine.xlsx", righe_coincidenti: 1, righe_ordine: 1, pezzi_caricati: 9, pezzi_ordinati: 10, mancanti: { A: 1 }, extra: {} };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order" ? response : url === "/auto-order/forniture" ? [batch] : { carichi: [receipt] } }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  expect(container.textContent).toContain("L’arrivo previsto indica solo una consegna futura");
  const find = [...container.querySelectorAll("button")].find(button => button.textContent === "Merce già arrivata? Cerca carico");
  await act(async () => find.click());
  expect(container.textContent).toContain("ordine.xlsx");
  expect(container.textContent).toContain("ricevuto il 06/11/2026");
  expect(container.textContent).toContain("Mancanti: A 1");
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(true);
  const link = [...container.querySelectorAll("button")].find(button => button.textContent === "Collega e chiudi senza nuovo carico");
  await act(async () => link.click());
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining("Il magazzino non sarà caricato nuovamente"));
  expect(api.post).toHaveBeenCalledWith("/auto-order/forniture/order-key/chiudi-con-carico/receipt-1", { version: 0, conferma_differenze: true });
  expect(container.textContent).not.toContain("Forniture pendenti");
  confirm.mockRestore();
});

test("annulla una fornitura segnata inviata solo dopo conferma e la rimuove dalle pendenti", async () => {
  const batch = { batch_key: "draft-key", stato: "INVIATO", version: 2, righe: [{ codice: "A", quantita: 10 }] };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order" ? response : [batch] }));
  api.patch.mockResolvedValue({ data: { ...batch, stato: "ANNULLATO", version: 3 } });
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(true);
  const cancel = [...container.querySelectorAll("button")].find(button => button.textContent === "Annulla fornitura");
  await act(async () => cancel.click());
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining("non è da considerare pendente"));
  expect(api.patch).toHaveBeenCalledWith("/auto-order/forniture/draft-key", { version: 2, stato: "ANNULLATO" });
  expect(container.textContent).not.toContain("Forniture pendenti");
  confirm.mockRestore();
});


test("3.1 pronto carica la quantita prevista e conferma con snapshot politica", async () => {
  const forecast = {
    mode: "CONFRONTO_SENZA_CONFERMA", operational_ready: true,
    policy_snapshot_key: "auto-order-3-1:test-snapshot",
    native_history_days: 90,
    operational_blockers: [],
    legacy_vending_reconciliation: { matched_rows: 10, canonical_events: 2, duplicate_copies: 8 },
    delivery_schedule: { delivery_date: "2026-11-20", cutoff_datetime: "2026-11-18T11:00:00+01:00" },
    summary: { stockout_risk: 0, supplementary_orders: 0, already_on_order: 0,
      vending_refills: 0, pieces_2: 5, pieces_3: 3, insufficient_data: 0,
      known_purchase_cost: 0, missing_purchase_costs: 0 },
    rows: [{ codice: "AUTO1", descrizione: "Prodotto automatico",
      quantita_2: 5, quantita_suggerita: 3, metodo_previsione: "BASELINE 10/30",
      motivazione: "Riordina tre pezzi", qualita_previsione: "OSSERVABILE",
      anomalie: [], domanda_negozio_gg: 1, domanda_vending_gg: 0,
      scorta_sicurezza: 1, inventory_position: 0, planned_vending_transfer: 0,
      metodo_negozio: "BASELINE 10/30", metodo_vending: "BASELINE 10/30" }],
  };
  api.get.mockImplementation(url => Promise.resolve({
    data: url === "/auto-order/confronto" ? forecast :
      url === "/auto-order" ? response : [],
  }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  await act(async () => container.querySelector('[data-testid="ao-use-3-1"]').click());
  expect(container.querySelector('[data-testid="ao-use-3-1"]').getAttribute("aria-pressed")).toBe("true");
  expect(container.querySelector('[data-testid="ao-vending-reconciled"]').textContent).toContain("2 vendite effettive");
  expect(container.querySelector('[data-testid="ao-vending-reconciled"]').textContent).toContain("8 copie");
  expect(container.textContent).toContain("La previsione usa il calendario di consegna del venerdì.");
  expect(container.querySelector('[data-testid="ao-quantity-AUTO1"]').value).toBe("3");
  const prompt = jest.spyOn(window, "prompt").mockReturnValue("Fornitore test");
  const open = jest.spyOn(window, "open").mockImplementation(() => null);
  for (const format of ["pdf", "excel"]) {
    expect(container.querySelector(`[data-testid="ao-${format}"]`).disabled).toBe(false);
    await act(async () => container.querySelector(`[data-testid="ao-${format}"]`).click());
    const url = new URL(open.mock.calls.at(-1)[0], "https://example.test");
    expect(url.pathname).toBe(`/api/auto-order/${format}`);
    expect(url.searchParams.get("policy_version")).toBe("AUTO_ORDER_3_1");
    expect(url.searchParams.get("policy_snapshot_key")).toBe(forecast.policy_snapshot_key);
    expect(url.searchParams.get("snapshot_key")).toBe("snapshot-1");
    expect(url.searchParams.has("batch_key")).toBe(false);
    expect(JSON.parse(url.searchParams.get("selezione"))).toEqual([{ codice: "AUTO1", quantita: 3 }]);
  }
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockResolvedValueOnce({ data: { ordinati: 1, batch_key: "saved-31" } });
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const submit = [...container.querySelectorAll("button")].find(button => button.textContent === "Crea ordine fornitore");
  await act(async () => submit.click());
  expect(api.post).toHaveBeenCalledWith("/auto-order/conferma", expect.objectContaining({
    policy_version: "AUTO_ORDER_3_1",
    policy_snapshot_key: "auto-order-3-1:test-snapshot",
    righe: [{ codice: "AUTO1", quantita: 3 }],
  }));
  await act(async () => container.querySelector('[data-testid="ao-pdf"]').click());
  expect(new URL(open.mock.calls.at(-1)[0], "https://example.test").searchParams.get("batch_key")).toBe("saved-31");
  await write(container.querySelector('[data-testid="ao-quantity-AUTO1"]'), "2");
  await act(async () => container.querySelector('[data-testid="ao-excel"]').click());
  const editedUrl = new URL(open.mock.calls.at(-1)[0], "https://example.test");
  expect(editedUrl.searchParams.has("batch_key")).toBe(false);
  expect(JSON.parse(editedUrl.searchParams.get("selezione"))).toEqual([{ codice: "AUTO1", quantita: 2 }]);
  expect(api.post).toHaveBeenCalledTimes(1);
  prompt.mockRestore();
  open.mockRestore();
});

test("3.1 senza parametri validi resta disabilitato e mantiene fallback 2.0", async () => {
  const forecast = {
    mode: "CONFRONTO_SENZA_CONFERMA",
    operational_ready: false,
    policy_snapshot_key: "snapshot-disabled",
    operational_blockers: ["Configurare il lead time reale del fornitore"],
    native_history_days: 90, summary: { pieces_2: 5, pieces_3: 3 }, rows: [],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order/confronto"
    ? forecast : url === "/auto-order" ? response : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  expect(container.querySelector('[data-testid="ao-use-3-1"]').disabled).toBe(true);
  expect(container.querySelector('[data-testid="ao-use-2"]').getAttribute("aria-pressed")).toBe("true");
  expect(container.querySelector('[data-testid="ao-quantity-AUTO1"]').value).toBe("5");
  expect(container.textContent).toContain("Configurare il lead time reale del fornitore");
});


test("2.0 resta iniziale e 3.1 con lead fisso mostra la consegna prevista", async () => {
  const forecast = {
    mode: "CONFRONTO_SENZA_CONFERMA", operational_ready: true,
    policy_snapshot_key: "auto-order-3-1:fixed-lead",
    native_history_days: 90, operational_blockers: [],
    summary: { pieces_2: 5, pieces_3: 3 },
    rows: [{
      codice: "AUTO1", quantita_suggerita: 3,
      qualita_previsione: "OSSERVABILE", anomalie: [],
      supplier_delivery_date: "2026-11-23",
    }],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order/confronto"
    ? forecast : url === "/auto-order" ? response : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  expect(container.querySelector('[data-testid="ao-use-2"]').getAttribute("aria-pressed")).toBe("true");
  expect(container.querySelector('[data-testid="ao-quantity-AUTO1"]').value).toBe("5");
  await act(async () => container.querySelector('[data-testid="ao-use-3-1"]').click());
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const deliveryInput = [...container.querySelectorAll('input[type="date"]')]
    .find(element => element.value === "2026-11-23");
  expect(deliveryInput).toBeDefined();
  expect(deliveryInput.readOnly).toBe(false);
});


test("calendario venerdì: permette di anticipare a giovedì la data di consegna", async () => {
  const forecast = {
    mode: "CONFRONTO_SENZA_CONFERMA",
    operational_ready: true,
    policy_snapshot_key: "auto-order-3-1:schedule-snapshot",
    native_history_days: 90, operational_blockers: [],
    delivery_schedule: {
      delivery_date: "2026-11-13",
      cutoff_datetime: "2026-11-11T11:00:00+01:00",
      cutoff_local_time: "11:00",
      late_for_this_friday: false,
    },
    summary: { stockout_risk: 0, supplementary_orders: 0, already_on_order: 0,
      vending_refills: 0, pieces_2: 5, pieces_3: 3, insufficient_data: 0,
      known_purchase_cost: 0, missing_purchase_costs: 0 },
    rows: [{
      codice: "AUTO1", descrizione: "Prodotto automatico",
      quantita_2: 5, quantita_suggerita: 3, metodo_previsione: "BASELINE 10/30",
      motivazione: "Consegna venerdì", qualita_previsione: "OSSERVABILE",
      anomalie: [], domanda_negozio_gg: 1, domanda_vending_gg: 0,
      scorta_sicurezza: 1, inventory_position: 0, planned_vending_transfer: 0,
      metodo_negozio: "BASELINE 10/30", metodo_vending: "BASELINE 10/30",
    }],
  };
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/auto-order/confronto"
    ? forecast : url === "/auto-order" ? response : [] }));
  await act(async () => container.querySelector('[data-testid="ao-refresh"]').click());
  await act(async () => container.querySelector('[data-testid="ao-use-3-1"]').click());
  const calendar = container.querySelector('[data-testid="ao-friday-schedule"]');
  expect(calendar.textContent).toContain("mercoledì");
  expect(calendar.textContent).toContain("11:00");
  expect(calendar.textContent).toContain("2026-11-13");
  await act(async () => container.querySelector('[data-testid="ao-conferma"]').click());
  const deliveryInput = [...container.querySelectorAll('input[type="date"]')]
    .find(element => element.value === "2026-11-13");
  expect(deliveryInput).toBeDefined();
  expect(deliveryInput.readOnly).toBe(false);
  await write(deliveryInput, "2026-11-12");
  expect(deliveryInput.value).toBe("2026-11-12");
  expect(container.textContent).toContain("Le quantità proposte restano calcolate sulla data ordinaria.");
  const submit = [...container.querySelectorAll("button")].find(button => button.textContent === "Crea ordine fornitore");
  await act(async () => submit.click());
  expect(api.post).toHaveBeenCalledWith("/auto-order/conferma", expect.objectContaining({
    policy_version: "AUTO_ORDER_3_1",
    data_consegna_prevista: "2026-11-12",
    policy_snapshot_key: "auto-order-3-1:schedule-snapshot",
  }));
});
