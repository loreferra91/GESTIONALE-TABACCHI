import { isBulkCategorySummary, parseBulkSales } from "./bulkSales";

const summaries = [
  ["10209", "ACCESSORI TABACCHI", 4, "6.40"],
  ["10008", "InalazioneSenzaCombustione", 8, "56.70"],
  ["10007", "TrinciatiPerSigarette", 2, "16.00"],
  ["10004", "Sigari", 1, "2.80"],
];

test.each(summaries)("riconosce il riepilogo %s %s", (codice, descrizione) => {
  expect(isBulkCategorySummary(codice, descrizione)).toBe(true);
});

test("esclude i riepiloghi dal formato verticale e conserva le vendite", () => {
  const text = [
    ...summaries.flat(),
    "AMMS338", "WINSTON BLUE", "2", "12.40",
  ].join("\n");

  const parsed = parseBulkSales(text, "2026-10-19", idx => `row-${idx}`);

  expect(parsed.excludedRows).toHaveLength(4);
  expect(parsed.rows).toEqual([expect.objectContaining({
    codice: "AMMS338",
    descrizione: "WINSTON BLUE",
    quantita: 2,
    importo: 12.4,
  })]);
});

test("non esclude un prodotto reale che condivide il codice 10008", () => {
  const parsed = parseBulkSales("10008\tOCB FILTRI\t1\t3.50", "2026-10-19", () => "row-0");

  expect(parsed.excludedRows).toHaveLength(0);
  expect(parsed.rows).toHaveLength(1);
});

test.each([['2.0', 2], ['2,0', 2], ['1.5', ''], ['1,5', ''], ['-1', ''], ['2x', ''], ['0', '']])('quantità %s diventa %s senza alterare le cifre', (input, expected) => {
  expect(parseBulkSales(`P1\tProdotto\t${input}\t6,40`, '2026-11-19').rows[0].quantita).toBe(expected);
});

test('conserva le righe incomplete per bloccare import parziali', () => {
  expect(parseBulkSales('P1;Prodotto', '2026-11-19').rows[0].quantita).toBe('');
});

test('anteprima somma stesso codice e blocca stock aggregato insufficiente', () => {
  const { bulkPreview } = require('./bulkSales');
  const rows = [2, 3].map(quantita => ({ codice: 'P1', quantita, importo: 10, data: '2026-11-19' }));
  const result = bulkPreview(rows, new Map([['P1', { giacenza_negozio: 4 }]]));
  expect(result.every(r => r._stato === 'stock insufficiente' && r._after === -1 && r._duplicates === 2)).toBe(true);
});

test('il formato verticale conserva le virgole decimali senza scambiare le colonne', () => {
  const result = parseBulkSales('P1\nProdotto\n2,0\n6,40', '2026-11-19');
  expect(result.rows).toHaveLength(1);
  expect(result.rows[0]).toMatchObject({ codice: 'P1', quantita: 2, importo: 6.4 });
});
