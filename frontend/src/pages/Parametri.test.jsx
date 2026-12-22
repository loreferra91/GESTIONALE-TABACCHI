import { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../components/Layout", () => ({ children }) => <main>{children}</main>);
jest.mock("../lib/api", () => ({
  API: "/api",
  api: { get: jest.fn(), put: jest.fn(), post: jest.fn() },
  apiErrorMessage: (_error, fallback) => fallback,
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

import Parametri from "./Parametri";
import { api } from "../lib/api";

let container;
let root;
const parameters = [
  { nome: "GIORNI_COPERTURA_MIN", valore: 7, descrizione: "Riordina sotto N giorni" },
  { nome: "LOTTO_SIGARETTE", valore: 10, descrizione: "Lotto standard per sigarette" },
  { nome: "AUTO_ORDER_WEEKLY_FRIDAY", valore: 1, descrizione: "Consegna venerdì" },
  { nome: "PARAMETRO_FUTURO", valore: 3, descrizione: "Voce aggiunta in futuro" },
];

beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  api.get.mockImplementation(path => Promise.resolve({ data: path === "/parametri" ? parameters : [] }));
  api.put.mockResolvedValue({ data: {} });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<Parametri />));
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  jest.resetAllMocks();
  delete global.IS_REACT_ACT_ENVIRONMENT;
});

test("raggruppa le impostazioni e conserva anche i parametri sconosciuti", () => {
  expect(container.textContent).toContain("Riordino automatico");
  expect(container.textContent).toContain("Lotti di acquisto");
  expect(container.textContent).toContain("Altri parametri");
  expect(container.querySelector('[data-testid="param-row-PARAMETRO_FUTURO"]')).not.toBeNull();
  expect(container.querySelector('[data-testid="param-input-AUTO_ORDER_WEEKLY_FRIDAY"]').value).toBe("1");
});

test("ricerca per nome leggibile e salva il valore modificato", async () => {
  const search = container.querySelector('input[type="search"]');
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(search, "copertura desiderata");
    search.dispatchEvent(new Event("input", { bubbles: true }));
  });
  expect(container.querySelector('[data-testid="param-row-GIORNI_COPERTURA_MIN"]')).toBeNull();
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(search, "riordina sotto");
    search.dispatchEvent(new Event("input", { bubbles: true }));
  });
  const input = container.querySelector('[data-testid="param-input-GIORNI_COPERTURA_MIN"]');
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, "9");
    input.dispatchEvent(new Event("focusout", { bubbles: true }));
  });
  expect(api.put).toHaveBeenCalledWith("/parametri/GIORNI_COPERTURA_MIN", { valore: 9 });
});
