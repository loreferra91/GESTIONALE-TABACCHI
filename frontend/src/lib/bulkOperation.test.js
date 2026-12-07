import { bulkOperationFor, confirmBulkOperation } from './bulkOperation';
beforeEach(() => {
  Object.defineProperty(global, 'crypto', { configurable: true, value: require('crypto').webcrypto });
  global.TextEncoder = require('util').TextEncoder;
  localStorage.clear();
});
test('recupera solo ID e digest dopo riapertura; nuova operazione dopo conferma', async () => {
  const payload = { codice: 'PRIVATO', quantita: 2 };
  const first = await bulkOperationFor(payload);
  const reopened = await bulkOperationFor(payload);
  expect(reopened.key).toBe(first.key);
  expect(JSON.stringify(localStorage)).not.toContain('PRIVATO');
  confirmBulkOperation(first);
  expect((await bulkOperationFor(payload)).key).not.toBe(first.key);
});
test('modificare payload non perde una richiesta precedente incerta', async () => {
  const first = await bulkOperationFor({ quantita: 1 });
  const second = await bulkOperationFor({ quantita: 2 });
  expect(first.key).not.toBe(second.key);
  expect((await bulkOperationFor({ quantita: 1 })).key).toBe(first.key);
});
