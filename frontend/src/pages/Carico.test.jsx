import { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../components/Layout", () => ({ children, title }) => (
  <main><h1>{title}</h1>{children}</main>
));

jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  apiErrorMessage: (_error, fallback) => fallback,
}));

jest.mock("sonner", () => ({
  toast: { success: jest.fn(), error: jest.fn() },
}));

import Carico from "./Carico";
import { api } from "../lib/api";
import { toast } from "sonner";

const write = async (input, value) => {
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
    setter.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
};

const product = {
  id: "product-1",
  codice: "SIG1",
  descrizione: "Articolo test",
  categoria: "SIGARETTE",
  prezzo: 5.5,
};

const smartVenueReceipt = {
  id: "order-1",
  batch_id: "receipt-1",
  codice: "SIG1",
  descrizione: "Articolo test",
  quantita: 10,
  data: "2026-10-30T01:00:00Z",
  file_sorgente: "Auto-Order Excel",
  smart_venue_applicabile: true,
  caricato_smart_venue: false,
};

let container;
let root;

beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  api.get.mockImplementation((path) => {
    if (path === "/prodotti") return Promise.resolve({ data: [product] });
    if (path === "/ordini") return Promise.resolve({ data: [smartVenueReceipt] });
    if (path === "/smart-venue") return Promise.resolve({ data: [{ codice: "SIG1", barcode: "0012345678901" }] });
    return Promise.reject(new Error(`Unexpected GET ${path}`));
  });
  api.post.mockImplementation((path) => {
    if (path === "/ordini/import-auto-order/preview") {
      return Promise.resolve({ data: {
        file: "ordine_20261020.xlsx",
        fornitore: "Deposito Rossi",
        data_ordine: "2026-10-20",
        selezione: "Tutte le categorie",
        supplier_order_batch_key: "confirmed-key",
        righe: [{ codice: "SIG1", descrizione: "Articolo test", quantita: 10, prezzo: 5.5 }],
        avvisi: [],
      } });
    }
    if (path === "/ordini/bulk") {
      return Promise.resolve({ data: {
        caricate: 1,
        prodotti_nuovi: 0,
        batch_id: "receipt-1",
        backup_id: "backup-1",
        gia_registrato: false,
      } });
    }
    return Promise.reject(new Error(`Unexpected POST ${path}`));
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<Carico />));
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  jest.clearAllMocks();
  delete global.IS_REACT_ACT_ENVIRONMENT;
});

test("importa l'Excel Auto-Order, chiede conferma con riepilogo e mostra l'esito", async () => {
  const file = new File(["xlsx"], "ordine_20261020.xlsx", {
    type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  });
  const input = container.querySelector('[data-testid="carico-import-excel"]');
  Object.defineProperty(input, "files", { configurable: true, value: [file] });
  await act(async () => input.dispatchEvent(new Event("change", { bubbles: true })));

  expect(api.post).toHaveBeenCalledWith(
    "/ordini/import-auto-order/preview",
    expect.any(FormData),
  );
  expect(container.querySelector('[data-testid="carico-import-summary"]')).not.toBeNull();
  expect(container.textContent).toContain("Deposito Rossi");
  expect(container.querySelector('[data-testid="carico-row-0-qta"]').value).toBe("10");
  expect(container.querySelector('[data-testid="carico-supplier-key"]').value).toBe("confirmed-key");

  await act(async () => container.querySelector('[data-testid="carico-conferma"]').click());
  expect(container.textContent).toContain("Confermare ordine e carico?");
  expect(container.textContent).toContain("55,00");

  const confirmButton = Array.from(container.querySelectorAll("button"))
    .find(button => button.textContent.includes("Conferma e aggiorna magazzino"));
  await act(async () => confirmButton.click());

  expect(api.post).toHaveBeenLastCalledWith(
    "/ordini/bulk",
    expect.objectContaining({
      file_sorgente: "Auto-Order Excel · ordine_20261020.xlsx",
      righe: [expect.objectContaining({ codice: "SIG1", quantita: 10, prezzo: 5.5 })],
      idempotency_key: expect.any(String),
      supplier_order_batch_key: "confirmed-key",
    }),
  );
  const summary = container.querySelector('[data-testid="carico-success-summary"]');
  expect(summary).not.toBeNull();
  expect(summary.textContent).toContain("Carico confermato");
  expect(summary.textContent).toContain("receipt-1");
  expect(summary.textContent).toContain("backup-1");
});

test("mostra il barcode Smart Venue tra sorgente e conferma del carico", () => {
  const barcodeCell = container.querySelector('[data-testid="carico-smart-barcode-SIG1"]');

  expect(barcodeCell).not.toBeNull();
  expect(barcodeCell.textContent).toBe("0012345678901");
  expect(barcodeCell.previousElementSibling.textContent).toContain("Auto-Order Excel");
  expect(barcodeCell.nextElementSibling.textContent).toContain("Conferma caricamento esterno");
});

test("annulla in blocco un carico Excel ancora pendente", async () => {
  const confirmSpy = jest.spyOn(window, "confirm").mockReturnValue(true);
  api.post.mockImplementationOnce(() => Promise.resolve({ data: {
    righe_annullate: 1,
    pezzi_annullati: 10,
  } }));

  await act(async () => container.querySelector('[data-testid="carico-annulla-receipt-1"]').click());

  expect(confirmSpy).toHaveBeenCalledWith(expect.stringContaining("Auto-Order Excel"));
  expect(api.post).toHaveBeenCalledWith("/ordini/bulk/receipt-1/annulla");
  confirmSpy.mockRestore();
});

test("blocca il carico se una riga del riepilogo sarebbe esclusa dal salvataggio", async () => {
  await write(container.querySelector('[data-testid="carico-search"]'), "SIG1");
  await act(async () => container.querySelector('[data-testid="carico-add-SIG1"]').click());
  await act(async () => container.querySelector('[data-testid="carico-add-empty"]').click());
  await write(container.querySelector('[data-testid="carico-row-1-qta"]'), "3");

  expect(container.querySelector('[data-testid="carico-invalid-rows"]').textContent).toContain("1 riga");
  expect(container.querySelector('[data-testid="carico-conferma"]').disabled).toBe(true);
  expect(api.post).not.toHaveBeenCalledWith("/ordini/bulk", expect.anything());

  await act(async () => container.querySelector('[data-testid="carico-row-1"] button').click());
  expect(container.querySelector('[data-testid="carico-conferma"]').disabled).toBe(false);
});

test("mantiene il catalogo disponibile se fallisce solo Smart Venue e consente di riprovare", async () => {
  await act(async () => root.unmount());
  api.get.mockImplementation(path => {
    if (path === "/prodotti") return Promise.resolve({ data: [product] });
    if (path === "/ordini") return Promise.resolve({ data: [] });
    if (path === "/smart-venue") return Promise.reject(new Error("unavailable"));
    return Promise.reject(new Error(`Unexpected GET ${path}`));
  });
  root = createRoot(container);
  await act(async () => root.render(<Carico />));

  expect(container.querySelector('[data-testid="carico-load-error"]').textContent).toContain("Smart Venue");
  await write(container.querySelector('[data-testid="carico-search"]'), "SIG1");
  expect(container.querySelector('[data-testid="carico-add-SIG1"]')).not.toBeNull();

  api.get.mockImplementation(path => Promise.resolve({ data: path === "/prodotti" ? [product] : [] }));
  await act(async () => container.querySelector('[data-testid="carico-load-error"] button').click());
  expect(container.querySelector('[data-testid="carico-load-error"]')).toBeNull();
});

test("non sostituisce una bozza senza conferma e segnala gli errori Auto-Order", async () => {
  await act(async () => container.querySelector('[data-testid="carico-add-empty"]').click());
  const confirmSpy = jest.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  const button = container.querySelector('[data-testid="carico-import-ao"]');
  await act(async () => button.click());
  expect(api.get).not.toHaveBeenCalledWith("/auto-order");
  api.get.mockImplementation(path => path === "/auto-order" ? Promise.reject(new Error("unavailable")) : Promise.resolve({ data: [] }));
  await act(async () => button.click());
  expect(container.querySelectorAll('[data-testid^="carico-row-"]')).not.toHaveLength(0);
  expect(toast.error).toHaveBeenCalledWith("Impossibile caricare la proposta Auto-Order");
  confirmSpy.mockRestore();
});
