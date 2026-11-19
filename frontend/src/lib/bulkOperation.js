// Only a SHA-256 digest and random operation ID persist; never sales or credentials.
const PREFIX = 'gestionale:bulk-operation:v1:';
export async function bulkOperationFor(payload) {
  const bytes = new TextEncoder().encode(JSON.stringify(payload));
  const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), b => b.toString(16).padStart(2, '0')).join('');
  const storageKey = PREFIX + hash;
  const acquire = () => {
    const saved = localStorage.getItem(storageKey);
    if (saved) {
      const record = JSON.parse(saved);
      if (typeof record.key !== 'string' || !record.key) throw new Error('Identificativo del caricamento non valido');
      return { ...record, storageKey };
    }
    const record = { key: crypto.randomUUID(), createdAt: new Date().toISOString() };
    // Fail closed if persistence is unavailable: an untracked retry is unsafe.
    localStorage.setItem(storageKey, JSON.stringify(record));
    return { ...record, storageKey };
  };
  return navigator.locks ? navigator.locks.request(storageKey, acquire) : acquire();
}
export function confirmBulkOperation(record) {
  if (record && JSON.parse(localStorage.getItem(record.storageKey) || 'null')?.key === record.key) {
    localStorage.removeItem(record.storageKey);
  }
}
