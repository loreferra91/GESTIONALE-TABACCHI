import { act } from "react";
import { createRoot } from "react-dom/client";
jest.mock("../components/Layout", () => ({ children }) => <main>{children}</main>);
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn() },
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));
import Vendite from "./Vendite";
import { api } from "../lib/api";
import { toast } from "sonner";
let container, root;
beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  Object.defineProperty(global, 'crypto', { configurable: true, value: require('crypto').webcrypto });
  global.TextEncoder = require('util').TextEncoder;
  localStorage.clear();
  api.get.mockImplementation(path => Promise.resolve({ data:
    path === '/vendite/totali' ? { importo: 1503, pezzi: 1002, righe: 501 } :
    path === '/prodotti' ? [{ codice: 'P1', prezzo: 5, giacenza_negozio: 5 }] :
    path.endsWith('/ultimo') || path.endsWith('/ultima') ? null : []
  }));
  container = document.createElement('div'); document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<Vendite />));
  await act(async () => [...container.querySelectorAll('button')].find(b => b.textContent === 'Bulk paste da Excel').click());
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); jest.resetAllMocks(); delete global.IS_REACT_ACT_ENVIRONMENT; });
async function paste(text) {
  const input = container.querySelector('[data-testid="bulk-text"]');
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, text);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}
test('blocca interamente un caricamento con quantità frazionaria', async () => {
  await paste('P1\tProdotto\t2\t10\nP1\tProdotto\t1,5\t5');
  await act(async () => container.querySelector('[data-testid="bulk-submit"]').click());
  expect(api.post).not.toHaveBeenCalled();
});
test('riutilizza la chiave dopo timeout e converte 2.0 in 2', async () => {
  api.post.mockRejectedValueOnce(new Error('timeout')).mockResolvedValueOnce({ data: { inseriti: 1, saltati: 0, batch_id: 'batch-1' } });
  await paste('P1\tProdotto\t2.0\t10');
  await act(async () => container.querySelector('[data-testid="bulk-submit"]').click());
  await act(async () => container.querySelector('[data-testid="bulk-submit"]').click());
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[0][1]).toEqual(api.post.mock.calls[1][1]);
  expect(api.post.mock.calls[0][1].righe[0].quantita).toBe(2);
  expect(api.post.mock.calls[0][1].idempotency_key).toBeTruthy();
});
test('mostra il conteggio completo indipendente dalla lista', () => {
  expect(container.textContent).toContain('Mostrate 0 di 501 vendite');
});

test('ignora le risposte di un giorno precedente e segnala gli errori del filtro corrente', async () => {
  const pending = {};
  api.get.mockImplementation((path, options) => {
    if (path === '/vendite' || path === '/vendite/totali') {
      const day = options?.params?.giorno;
      return new Promise((resolve, reject) => { pending[`${day}:${path}`] = { resolve, reject }; });
    }
    return Promise.resolve({ data: [] });
  });
  const filter = container.querySelector('[data-testid="vend-giorno-filter"]');
  const setDay = async day => act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(filter, day);
    filter.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await setDay('2026-10-10');
  await setDay('2026-10-11');
  await act(async () => {
    pending['2026-10-11:/vendite'].resolve({ data: [{ id: 'new', data: '2026-10-11T12:00:00Z', codice: 'NEW', descrizione: 'Nuovo', quantita: 1, importo: 5 }] });
    pending['2026-10-11:/vendite/totali'].resolve({ data: { importo: 5, pezzi: 1, righe: 1 } });
  });
  await act(async () => {
    pending['2026-10-10:/vendite'].resolve({ data: [{ id: 'old', data: '2026-10-10T12:00:00Z', codice: 'OLD', descrizione: 'Vecchio', quantita: 1, importo: 9 }] });
    pending['2026-10-10:/vendite/totali'].resolve({ data: { importo: 9, pezzi: 1, righe: 1 } });
  });
  expect(container.querySelector('[data-testid="vend-row-new"]')).not.toBeNull();
  expect(container.querySelector('[data-testid="vend-row-old"]')).toBeNull();
  await setDay('2026-10-12');
  await act(async () => pending['2026-10-12:/vendite'].reject(new Error('offline')));
  expect(container.querySelector('[data-testid="vend-load-error"]')).not.toBeNull();
  expect(container.querySelector('[data-testid="vend-row-new"]')).toBeNull();
});

test('blocks the whole bulk request when duplicate product rows exceed shop stock', async () => {
  await paste('P1\tProdotto\t3\t15\nP1\tProdotto\t3\t15');
  expect(container.querySelector('[data-testid="bulk-row-0-projected"]').textContent).toContain('-1');
  expect(container.querySelector('[data-testid="bulk-row-1-projected"]').textContent).toContain('-1');
  await act(async () => container.querySelector('[data-testid="bulk-submit"]').click());
  expect(api.post).not.toHaveBeenCalled();
});

test("mostra il motivo e la riga quando l'API rifiuta l'import CSV", async () => {
  api.post.mockResolvedValueOnce({
    data: { righe: 1, importabile: true, contabilita_csv: { righe: 1 } },
  }).mockRejectedValueOnce({
    response: { status: 409, data: { detail: {
      message: "Import CSV rifiutato: nessuna vendita registrata",
      errori: [{ riga: 27, errore: "giacenza insufficiente nella colonna B02" }],
    } } },
  });

  const tab = [...container.querySelectorAll("button")].find(button => button.textContent === "Importa CSV Vending");
  await act(async () => tab.click());
  const input = container.querySelector('[data-testid="csv-file"]');
  const file = new File(["csv"], "vendite.csv", { type: "text/csv" });
  Object.defineProperty(input, "files", { value: [file] });
  await act(async () => input.dispatchEvent(new Event("change", { bubbles: true })));
  await act(async () => container.querySelector('[data-testid="csv-confirm"]').click());

  expect(api.post).toHaveBeenNthCalledWith(2, "/vendite/import-csv-vending", expect.any(FormData), {
    params: { pagamento: "CONTANTI" },
  });
  expect(api.post.mock.calls[1][1].get("file")).toBe(file);
  expect(toast.error).toHaveBeenCalledWith(
    "Import CSV rifiutato: nessuna vendita registrata · Riga 27: giacenza insufficiente nella colonna B02",
  );
});


test("consente la conferma esplicita solo per il conflitto temporale", async () => {
  const confirm = jest.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  try {
    api.post.mockResolvedValueOnce({ data: {
      righe: 2, importabile: false, contabilita_csv: { righe: 2 },
      colonne_vendite_precedenti_alla_giacenza: ["B11"],
      conferma_giacenza_token: "preview-token",
    } }).mockResolvedValueOnce({ data: { inseriti: 2, righe_confermate_con_scarico: 1 } });
    const tab = [...container.querySelectorAll("button")].find(button => button.textContent === "Importa CSV Vending");
    await act(async () => tab.click());
    const input = container.querySelector('[data-testid="csv-file"]');
    Object.defineProperty(input, "files", { value: [new File(["csv"], "vendite.csv")] });
    await act(async () => input.dispatchEvent(new Event("change", { bubbles: true })));
    expect(container.querySelector('[data-testid="csv-confirm"]').disabled).toBe(true);
    const button = container.querySelector('[data-testid="csv-confirm-override"]');
    await act(async () => button.click());
    expect(api.post).toHaveBeenCalledTimes(1);
    await act(async () => button.click());
    expect(api.post).toHaveBeenNthCalledWith(2, "/vendite/import-csv-vending", expect.any(FormData), {
      params: { pagamento: "CONTANTI", conferma_giacenza_token: "preview-token" },
    });
    expect(confirm.mock.calls[1][0]).toContain("SCALATE");
    expect(container.textContent).toContain("Vendite confermate con scarico nonostante il warning: 1");
  } finally {
    confirm.mockRestore();
  }
});

test("riconcilia la vendita precedente alla ricarica solo dopo il conteggio confermato", async () => {
  const prompt = jest.spyOn(window, "prompt").mockReturnValueOnce("2").mockReturnValueOnce("1");
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(true);
  try {
    api.post.mockResolvedValueOnce({ data: {
      righe: 2, importabile: false, contabilita_csv: { righe: 2 },
      riconcilia_ricarica: { token: "refill-token", colonna: "A07", event_key: "sale-1",
        presenti_prima: 1, pezzi_caricati: 4 },
      vendite: [{ riga: 1, data: "2026-10-04T09:36:00", csv_event_key: "sale-1",
        nome: "WINSTON BLUE", colonna: "A07", prezzo: 5.8, pagamento: "CONTANTI" }],
    } }).mockResolvedValueOnce({ data: { inseriti: 2, righe_da_scalare: 1 } });
    const tab = [...container.querySelectorAll("button")].find(button => button.textContent === "Importa CSV Vending");
    await act(async () => tab.click());
    const input = container.querySelector('[data-testid="csv-file"]');
    Object.defineProperty(input, "files", { value: [new File(["csv"], "vendite.csv")] });
    await act(async () => input.dispatchEvent(new Event("change", { bubbles: true })));
    const button = container.querySelector('[data-testid="csv-confirm-refill"]');
    expect(button).not.toBeNull();
    expect(container.textContent).toContain("Riconcilia: già compresa prima della ricarica");
    await act(async () => button.click());
    expect(api.post).toHaveBeenCalledTimes(1);
    await act(async () => button.click());
    expect(api.post).toHaveBeenNthCalledWith(2, "/vendite/import-csv-vending", expect.any(FormData), {
      params: { pagamento: "CONTANTI", riconcilia_ricarica_token: "refill-token", presenti_prima_ricarica: 1 },
    });
    expect(confirm).toHaveBeenCalledTimes(1);
  } finally {
    prompt.mockRestore();
    confirm.mockRestore();
  }
});

test("chiede una decisione distinta per ogni colonna prima di importare", async () => {
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(true);
  try {
    api.post.mockResolvedValueOnce({ data: {
      righe: 3, righe_da_scalare: 1, importabile: false,
      contabilita_csv: { righe: 3 },
      riconcilia_colonne: { token: "columns-token", colonne: [
        { colonna: "A08", vendite: 1, giacenza: 4 },
        { colonna: "C11", vendite: 1, giacenza: 3 },
      ] },
      vendite: [],
    } }).mockResolvedValueOnce({ data: { inseriti: 3, righe_da_scalare: 2 } });
    await act(async () => [...container.querySelectorAll("button")].find(button => button.textContent === "Importa CSV Vending").click());
    const input = container.querySelector('[data-testid="csv-file"]');
    Object.defineProperty(input, "files", { value: [new File(["csv"], "vendite.csv")] });
    await act(async () => input.dispatchEvent(new Event("change", { bubbles: true })));
    const button = container.querySelector('[data-testid="csv-confirm-columns"]');
    expect(button.disabled).toBe(true);
    const choose = async (column, value) => {
      const select = container.querySelector(`[data-testid="csv-column-decision-${column}"]`);
      await act(async () => {
        select.value = value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
      });
    };
    await choose("A08", "GIA_COMPRESA");
    expect(button.disabled).toBe(true);
    await choose("C11", "DA_SCALARE");
    expect(button.disabled).toBe(false);
    expect(container.textContent).toContain("nuove vendite da scalare: 2");
    await act(async () => button.click());
    expect(confirm.mock.calls[0][0]).toContain("A08: 1 vendita già comprese");
    expect(api.post).toHaveBeenNthCalledWith(2, "/vendite/import-csv-vending", expect.any(FormData), {
      params: { pagamento: "CONTANTI", riconcilia_colonne_token: "columns-token",
        riconcilia_colonne_scelte: JSON.stringify({ A08: "GIA_COMPRESA", C11: "DA_SCALARE" }) },
    });
  } finally {
    confirm.mockRestore();
  }
});

test('mantiene la chiave dopo un timeout e ne crea una nuova se cambia la vendita', async () => {
  await act(async () => container.querySelector('[data-testid="vend-tab-manuale"]').click());
  const edit = async (testId, value) => {
    const input = container.querySelector(`[data-testid="${testId}"]`);
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
  };
  await edit('vend-codice', 'P1');
  await edit('vend-importo', '5');
  api.post.mockRejectedValueOnce(new Error('timeout'))
    .mockRejectedValueOnce(new Error('timeout'))
    .mockResolvedValueOnce({ data: { id: 'sale-1', codice: 'P1', importo: 6 } });
  const save = async () => act(async () => container.querySelector('[data-testid="vend-save-btn"]').click());
  await save();
  await save();
  expect(api.post.mock.calls[0][2].headers['X-Idempotency-Key']).toBe(api.post.mock.calls[1][2].headers['X-Idempotency-Key']);
  const confirm = jest.spyOn(window, 'confirm').mockReturnValue(true);
  try {
    await edit('vend-importo', '6');
    await save();
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(api.post.mock.calls[2][2].headers['X-Idempotency-Key']).not.toBe(api.post.mock.calls[1][2].headers['X-Idempotency-Key']);
  } finally {
    confirm.mockRestore();
  }
});

test('aggiorna le giacenze dei prodotti dopo inserimento e annullamento bulk', async () => {
  let stock = 8;
  api.get.mockImplementation(path => Promise.resolve({ data:
    path === '/vendite/totali' ? { importo: 1503, pezzi: 1002, righe: 501 } :
    path === '/prodotti' ? [{ codice: 'P1', prezzo: 5, giacenza_negozio: stock }] :
    path.endsWith('/ultimo') || path.endsWith('/ultima') ? null : []
  }));
  api.post.mockResolvedValueOnce({ data: { inseriti: 1, saltati: 0, batch_id: 'batch-1' } })
    .mockImplementationOnce(async () => { stock = 10; return { data: { rimossi: 1 } }; });
  const confirm = jest.spyOn(window, 'confirm').mockReturnValue(true);
  try {
    await paste('P1\tProdotto\t2\t10');
    await act(async () => container.querySelector('[data-testid="bulk-submit"]').click());
    expect(api.get.mock.calls.filter(([path]) => path === '/prodotti')).toHaveLength(2);
    await paste('P1\tProdotto\t2\t10');
    expect(container.querySelector('[data-testid="bulk-row-0-projected"]').textContent).toBe('6');
    await act(async () => container.querySelector('[data-testid="bulk-last-import-button"]').click());
    expect(api.post).toHaveBeenLastCalledWith('/vendite/bulk/batch-1/annulla');
    expect(api.get.mock.calls.filter(([path]) => path === '/prodotti')).toHaveLength(3);
    expect(container.querySelector('[data-testid="bulk-row-0-projected"]').textContent).toBe('8');
  } finally {
    confirm.mockRestore();
  }
});
