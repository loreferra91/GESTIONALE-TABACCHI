// Read-only second opinion on the current draft. The server still validates orders.
export function reviewOrder(comparison, draftRows, dataQuality = "DATI_AFFIDABILI", scheduleReady = true) {
  if (!Array.isArray(comparison?.rows)) return [];
  const draftByCode = new Map((draftRows || []).map(row => [row.codice, Number(row.qta_da_ordinare) || 0]));
  const alerts = [];
  for (const row of comparison.rows) {
    const quantity = draftByCode.get(row.codice) || 0;
    const calculated = Number(row.quantita_calcolata_3_1 ?? row.quantita_suggerita) || 0;
    const lot = Math.max(1, Number(row.lotto_ordine) || 1);
    const reliable = dataQuality === "DATI_AFFIDABILI" &&
      row.qualita_previsione === "OSSERVABILE" && !(row.anomalie || []).length;
    const reasons = [];
    let priority = 0;
    if (row.rischio_prima_arrivo_pendente) {
      reasons.push(`Possibile esaurimento il ${row.data_rischio_esaurimento || "giorno da verificare"} prima della fornitura prevista il ${row.data_prossima_consegna || "giorno da verificare"}.`);
      priority = 3;
    }
    if (scheduleReady && !reliable && calculated > 0 && quantity === 0) {
      reasons.push("Il calcolo rileva un possibile fabbisogno, ma i dati non bastano per proporre una quantità: verifica vendite e scorte.");
      priority = Math.max(priority, 2);
    }
    if (reliable) {
      for (const [channel, label] of [["NEGOZIO", "negozio"], ["VENDING", "distributore"]]) {
        const trend = row.andamento_vendite?.[channel];
        if (trend?.accelerating) {
          reasons.push(`Vendite ${label} in accelerazione: ${trend.last_7_days} pezzi negli ultimi 7 giorni completi, ${trend.previous_21_days} nei 21 precedenti.`);
          priority = Math.max(priority, 2);
        }
      }
      const gap = calculated - quantity;
      if (scheduleReady && calculated > 0 && gap >= Math.max(lot, Math.ceil(calculated / 2))) {
        reasons.push(`La bozza contiene ${quantity} pezzi; la stima alternativa ne calcola ${calculated}. Controlla se l'articolo o la quantità sono sfuggiti.`);
        priority = Math.max(priority, quantity === 0 ? 3 : 2);
      } else if (scheduleReady && quantity > 0 && -gap >= Math.max(lot, Math.ceil(Math.max(1, calculated) / 2))) {
        reasons.push(`La bozza contiene ${quantity} pezzi; la stima alternativa ne calcola ${calculated}. Controlla il rischio di eccedenza.`);
        priority = Math.max(priority, 1);
      }
    }
    if (reasons.length) alerts.push({
      codice: row.codice, descrizione: row.descrizione || row.codice,
      quantity, calculated, priority, reasons, reliable,
    });
  }
  return alerts.sort((a, b) => b.priority - a.priority || a.codice.localeCompare(b.codice));
}
