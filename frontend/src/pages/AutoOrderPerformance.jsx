import { useRef, useState } from "react";
import Layout from "../components/Layout";

const CHECK_STATES = ["0", "POSITIVE", "BL", "ND", "NA"];

function saveJson(data, name) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  URL.revokeObjectURL(url);
}

export default function AutoOrderPerformance() {
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const [cycle, setCycle] = useState("");
  const [code, setCode] = useState("");
  const [channel, setChannel] = useState("SHOP");
  const [state, setState] = useState("ND");
  const [quantity, setQuantity] = useState("");
  const [note, setNote] = useState("");
  const [allColumns, setAllColumns] = useState(false);
  const lastSubmitted = useRef("");

  async function importReport(event) {
    setError("");
    try {
      const file = event.target.files?.[0];
      if (!file) return;
      const parsed = JSON.parse(await file.text());
      if (parsed.kind !== "auto_order_offline_replay_v1" || !parsed.scenarios) throw new Error("Rapporto non valido");
      setReport(parsed);
    } catch (issue) {
      setReport(null);
      setError(issue.message);
    }
  }

  function exportCheck(event) {
    event.preventDefault();
    if (!cycle.trim() || !code.trim() || (state === "POSITIVE" && !(Number.isInteger(Number(quantity)) && Number(quantity) > 0))) {
      setError("Completa ciclo, codice e quantità positiva quando necessaria.");
      return;
    }
    const fingerprint = JSON.stringify([cycle, code, channel, state, quantity, note, allColumns]);
    if (fingerprint === lastSubmitted.current) return;
    const instant = new Date().toISOString();
    const eventId = `${cycle.trim()}:${code.trim()}:${channel}:${instant}`;
    saveJson({ event_id: eventId, cycle_id: cycle.trim(), revision_id: "r0", code: code.trim(),
      channel, kind: "physical_check", occurred_at: instant,
      payload: { state, quantity: state === "0" ? 0 : state === "POSITIVE" ? Number(quantity) : null,
        note: note.trim(), all_active_columns_verified: channel === "VENDING" && allColumns } },
    `auto-order-check-${Date.now()}.json`);
    lastSubmitted.current = fingerprint;
    setError("");
  }

  function exportFirstDraft() {
    try {
      const key = window.sessionStorage.getItem("auto-order-pilot-latest-key");
      const draft = key && window.sessionStorage.getItem(key);
      if (!draft) throw new Error("Nessuna prima bozza disponibile in questa sessione.");
      const parsed = JSON.parse(draft);
      if (parsed.kind !== "auto_order_first_draft_v1") throw new Error("Prima bozza non valida.");
      saveJson(parsed, `auto-order-first-draft-${Date.now()}.json`);
      setError("");
    } catch (issue) {
      setError(issue.message);
    }
  }

  const baseline = report?.scenarios?.[String(report.baseline_target)];
  return (
    <Layout title="Performance Auto-Order" subtitle="Laboratorio locale del pilota; nessuna conferma ordine">
      <div className="space-y-6 p-4">
        <section className="rounded-lg border bg-white p-4">
          <h2 className="text-lg font-semibold">Rapporto offline</h2>
          <p className="text-sm">Il file rimane nel browser. Carica un replay generato dallo script locale.</p>
          <input aria-label="Rapporto replay JSON" type="file" accept=".json,application/json" onChange={importReport} />
          {report && <p className="mt-2 text-sm">Parità: {report.parity?.status}. Giorno decisione: {report.decision_at_rome}. Articoli: {Object.keys(baseline?.rows || {}).length}.</p>}
          {report && <div className="mt-3 overflow-x-auto"><table className="min-w-full text-sm"><thead><tr><th>Codice</th><th>2.0</th><th>3.1 calcolata</th><th>3.1 ordinabile</th><th>Blocco</th></tr></thead><tbody>
            {Object.values(baseline?.rows || {}).map(row => <tr key={row.code} className="border-t"><td>{row.code}</td><td>{row.quantity_2}</td><td>{row.quantity_calculated}</td><td>{row.quantity_orderable}</td><td>{row.blockers.join(", ") || "—"}</td></tr>)}
          </tbody></table></div>}
        </section>
        <section className="rounded-lg border bg-white p-4">
          <h2 className="text-lg font-semibold">Conta fisica rapida</h2>
          <button type="button" className="mb-3 rounded border border-slate-400 p-2" onClick={exportFirstDraft}>Scarica prima bozza e avvisi</button>
          <p className="text-sm">0 è verificato; BL bloccato; ND sconosciuto; NA non applicabile. Per vending registra ogni colonna nel testo della nota.</p>
          <form onSubmit={exportCheck} className="mt-3 grid gap-3 sm:grid-cols-2">
            <label>Ciclo<input className="block w-full border p-2" value={cycle} onChange={e => setCycle(e.target.value)} placeholder="2027-W01" /></label>
            <label>Codice<input className="block w-full border p-2" value={code} onChange={e => setCode(e.target.value)} /></label>
            <label>Canale<select className="block w-full border p-2" value={channel} onChange={e => setChannel(e.target.value)}><option value="SHOP">Negozio</option><option value="VENDING">Vending</option></select></label>
            <label>Esito<select className="block w-full border p-2" value={state} onChange={e => setState(e.target.value)}>{CHECK_STATES.map(value => <option key={value}>{value}</option>)}</select></label>
            {state === "POSITIVE" && <label>Quantità<input className="block w-full border p-2" type="number" min="1" step="1" value={quantity} onChange={e => setQuantity(e.target.value)} /></label>}
            <label>Nota / colonna<input className="block w-full border p-2" value={note} onChange={e => setNote(e.target.value)} /></label>
            {channel === "VENDING" && <label className="flex items-center gap-2"><input type="checkbox" checked={allColumns} onChange={e => setAllColumns(e.target.checked)} />Tutte le colonne attive verificate</label>}
            <button type="submit" className="rounded bg-slate-900 p-3 font-semibold text-white">Scarica evento JSON</button>
          </form>
          {error && <p role="alert" className="mt-2 text-red-700">{error}</p>}
          <p className="mt-2 text-xs">Importa il JSON nel registro locale con scripts/auto_order_pilot.py. Questa pagina non salva dati nel Gestionale.</p>
        </section>
      </div>
    </Layout>
  );
}
