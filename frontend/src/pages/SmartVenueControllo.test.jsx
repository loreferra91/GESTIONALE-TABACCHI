import { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../components/Layout", () => ({ children, title }) => <main><h1>{title}</h1>{children}</main>);
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  apiErrorMessage: (_error, fallback) => fallback,
}));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), warning: jest.fn(), error: jest.fn() } }));

import SmartVenueControllo from "./SmartVenueControllo";
import { api } from "../lib/api";

let container;
let root;

async function writeText(value) {
  const input = container.querySelector('[data-testid="smart-venue-bulk-text"]');
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  api.get.mockResolvedValue({ data: [{ codice: "P1", descrizione: "Esistente", stato: "ALLINEATO", differenza: 0 }] });
  api.post.mockImplementation(url => Promise.resolve({ data: url.endsWith("/preview")
    ? { righe: [{ codice: "P1", descrizione: "Prodotto", stato: "ALLINEATO", differenza: 0 }], errori: [], preview_sha256: "digest-1" }
    : { righe: [], created_at: "2026-12-12T10:00:00Z", prodotti: 1 } }));
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<SmartVenueControllo />));
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  jest.clearAllMocks();
  delete global.IS_REACT_ACT_ENVIRONMENT;
});

test("salva solo il testo corrispondente all'anteprima", async () => {
  const save = container.querySelector('[data-testid="smart-venue-bulk-save"]');
  await writeText("P1\n5");
  expect(save.disabled).toBe(true);
  await act(async () => container.querySelector('[data-testid="smart-venue-bulk-preview"]').click());
  expect(save.disabled).toBe(false);
  await writeText("P1\n6");
  expect(save.disabled).toBe(true);
  await writeText("P1\n5");
  expect(save.disabled).toBe(false);
  await act(async () => save.click());
  expect(api.post).toHaveBeenLastCalledWith("/smart-venue/bulk/import", { testo: "P1\n5", preview_sha256: "digest-1" });
  expect(save.disabled).toBe(true);
});
