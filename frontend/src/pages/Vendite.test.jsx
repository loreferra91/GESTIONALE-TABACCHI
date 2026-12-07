import { act } from "react";
import { createRoot } from "react-dom/client";
jest.mock("../components/Layout", () => ({ children }) => <main>{children}</main>);
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, apiErrorMessage: (_e, fallback) => fallback }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn() } }));
import Vendite from "./Vendite";
import { api } from "../lib/api";
let container, root;
beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  Object.defineProperty(global, 'crypto', { configurable: true, value: require('crypto').webcrypto });
  global.TextEncoder = require('util').TextEncoder;
  localStorage.clear();
  api.get.mockImplementation(path => Promise.resolve({ data:
    path === '/vendite/totali' ? { importo: 1503, pezzi: 1002, righe: 501 } :
    path === '/prodotti' ? [{ codice: 'P1', prezzo: 5 }] :
    path.endsWith('/ultimo') || path.endsWith('/ultima') ? null : []
  }));
  container = document.createElement('div'); document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<Vendite />));
  await act(async () => [...container.querySelectorAll('button')].find(b => b.textContent === 'Bulk paste da Excel').click());
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); jest.clearAllMocks(); delete global.IS_REACT_ACT_ENVIRONMENT; });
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
    expect(container.querySelector('[data-testid="bulk-preview-row-0"]').textContent).toContain('86OK');
    await act(async () => container.querySelector('[data-testid="bulk-last-import-button"]').click());
    expect(api.post).toHaveBeenLastCalledWith('/vendite/bulk/batch-1/annulla');
    expect(api.get.mock.calls.filter(([path]) => path === '/prodotti')).toHaveLength(3);
    expect(container.querySelector('[data-testid="bulk-preview-row-0"]').textContent).toContain('108OK');
  } finally {
    confirm.mockRestore();
  }
});
