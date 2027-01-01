import { useCallback, useEffect, useState, useRef, useMemo } from "react";
import Layout from "../components/Layout";
import { api, apiErrorMessage } from "../lib/api";
import { Card, Badge, formatEur, formatNum } from "../components/UI";
import { toast } from "sonner";
import { ArrowCounterClockwise, ArrowClockwise, Trash } from "@phosphor-icons/react";
import { parseBulkQuantity, parseBulkSales } from "../lib/bulkSales";
import { clearPendingBulkRequest, getOrCreateBulkRequest, hasPendingBulkRequest } from "../lib/bulkIdempotency";

function UndoLastPanel({ testId, title, createdAt, description, buttonLabel, busy, disabled, onUndo }) {
  return (
    <div data-testid={testId} className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-md border border-amber-200 bg-amber-50 p-3">
      <div>
        <div className="text-sm font-bold text-amber-950">{title}</div>
        <div className="mt-0.5 text-xs text-amber-800">
          {createdAt ? `${new Date(createdAt).toLocaleString("it-IT")} · ` : ""}{description}
        </div>
      </div>
      <button
        type="button"
        data-testid={`${testId}-button`}
        onClick={onUndo}
        disabled={busy || disabled}
        aria-busy={busy}
        className="inline-flex items-center justify-center gap-2 rounded-md border border-red-300 bg-white px-4 py-2 text-sm font-bold text-red-700 transition-colors hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-60"
      >
        <ArrowCounterClockwise size={17} className={busy ? "animate-spin" : ""} aria-hidden="true" />
        {busy ? "Annullamento…" : buttonLabel}
      </button>
    </div>
  );
}

export default function Vendite() {
  const [rows, setRows] = useState([]);
  const [totals, setTotals] = useState({ importo: 0, pezzi: 0, righe: 0 });
  const bulkRequest = useRef(null);
  const bulkBusy = useRef(false);
  const salesLoadId = useRef(0);
  const [salesLoadError, setSalesLoadError] = useState("");
  const [giorno, setGiorno] = useState(new Date().toLocaleDateString("en-CA", { timeZone: "Europe/Rome" }));
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Europe/Rome" });
  const [form, setForm] = useState({ data: today, codice: "", descrizione: "", quantita: 1, importo: 0, canale: "NEGOZIO", pagamento: "CONTANTI", colonna: "" });
  const [vendingColumns, setVendingColumns] = useState([]);
  const [tab, setTab] = useState("manuale"); // manuale | bulk | csv
  const [bulkText, setBulkText] = useState("");
  const [bulkCanale, setBulkCanale] = useState("NEGOZIO");
  const [bulkPagamento, setBulkPagamento] = useState("CONTANTI");
  const [bulkData, setBulkData] = useState(today);
  const [bulkResult, setBulkResult] = useState(null);
  const [bulkRows, setBulkRows] = useState([]); // canonical editable rows for preview
  const [bulkExcludedRows, setBulkExcludedRows] = useState([]);
  const [bulkImporting, setBulkImporting] = useState(false);
  const [lastBulkImport, setLastBulkImport] = useState(undefined);
  const [bulkUndoing, setBulkUndoing] = useState(false);
  const [lastManualSale, setLastManualSale] = useState(undefined);
  const [manualUndoing, setManualUndoing] = useState(false);
  const [manualSaving, setManualSaving] = useState(false);
  const manualIdempotencyKey = useRef(null);
  const manualRequestSignature = useRef(null);
  const manualOutcomeUnknown = useRef(false);
  const csvRef = useRef(null);
  const csvBusy = useRef(false);
  const [csvResult, setCsvResult] = useState(null);
  const [csvPag, setCsvPag] = useState("CONTANTI");
  const [csvFile, setCsvFile] = useState(null);
  const [csvPreview, setCsvPreview] = useState(null);
  const [csvColumnDecisions, setCsvColumnDecisions] = useState({});
  const [csvPreviewing, setCsvPreviewing] = useState(false);
  const [csvImporting, setCsvImporting] = useState(false);
  const [lastCsvImport, setLastCsvImport] = useState(undefined);
  const [csvUndoing, setCsvUndoing] = useState(false);
  const [prodMap, setProdMap] = useState(new Map());

  const loadProducts = useCallback(async () => {
    try {
      const r = await api.get("/prodotti", { params: { limit: 5000 } });
      const m = new Map();
      (r.data || []).forEach(p => m.set(p.codice, p));
      setProdMap(m);
    } catch (error) {
      toast.error(apiErrorMessage(error, "Impossibile aggiornare le giacenze dei prodotti"));
    }
  }, []);
  useEffect(() => {
    loadProducts();
    api.get("/vending").then(r => setVendingColumns(r.data || []));
  }, [loadProducts]);

  const load = useCallback(async () => {
    const requestId = ++salesLoadId.current;
    setSalesLoadError("");
    setRows([]);
    setTotals({ importo: 0, pezzi: 0, righe: 0 });
    try {
      const [r, t] = await Promise.all([
        api.get("/vendite", { params: { giorno } }),
        api.get("/vendite/totali", { params: { giorno } }),
      ]);
      if (requestId !== salesLoadId.current) return false;
      setRows(r.data);
      setTotals(t.data);
      return true;
    } catch (error) {
      if (requestId !== salesLoadId.current) return false;
      setSalesLoadError(apiErrorMessage(error, "Impossibile caricare le vendite del giorno"));
      return false;
    }
  }, [giorno]);
  useEffect(() => {
    load();
    return () => { salesLoadId.current += 1; };
  }, [load]);

  const loadLastBulkImport = useCallback(async () => {
    try {
      const r = await api.get("/vendite/bulk/ultimo");
      setLastBulkImport(r.data || null);
    } catch (error) {
      console.error("loadLastBulkImport failed:", error);
      setLastBulkImport(null);
    }
  }, []);
  useEffect(() => { loadLastBulkImport(); }, [loadLastBulkImport]);

  const loadLastManualSale = useCallback(async () => {
    try {
      const r = await api.get("/vendite/manuale/ultima");
      setLastManualSale(r.data || null);
    } catch (error) {
      console.error("loadLastManualSale failed:", error);
      setLastManualSale(null);
    }
  }, []);
  useEffect(() => { loadLastManualSale(); }, [loadLastManualSale]);

  const loadLastCsvImport = useCallback(async () => {
    try {
      const r = await api.get("/vendite/csv/ultimo");
      setLastCsvImport(r.data || null);
    } catch (error) {
      console.error("loadLastCsvImport failed:", error);
      setLastCsvImport(null);
    }
  }, []);
  useEffect(() => { loadLastCsvImport(); }, [loadLastCsvImport]);

  const save = async () => {
    if (manualUndoing || manualSaving) return;
    if (!form.codice || !form.importo) { toast.error("Compila codice e importo"); return; }
    if (form.canale === "VENDING" && !form.colonna) { toast.error("Seleziona la colonna Vending"); return; }
    const requestSignature = JSON.stringify(form);
    if (manualRequestSignature.current !== requestSignature) {
      if (manualOutcomeUnknown.current && !window.confirm("La vendita precedente potrebbe essere stata registrata. Verifica l'elenco prima di registrare una nuova vendita. Vuoi continuare?")) return;
      manualIdempotencyKey.current = crypto.randomUUID();
      manualRequestSignature.current = requestSignature;
      manualOutcomeUnknown.current = false;
    }
    setManualSaving(true);
    try {
      const r = await api.post("/vendite", form, {
        headers: { "X-Idempotency-Key": manualIdempotencyKey.current },
      });
      manualIdempotencyKey.current = null;
      manualRequestSignature.current = null;
      manualOutcomeUnknown.current = false;
      setLastManualSale(r.data);
      toast.success("Vendita registrata");
      setForm({ ...form, codice: "", descrizione: "", quantita: 1, importo: 0, colonna: "" });
      await load();
    } catch (error) {
      if (!error.response) manualOutcomeUnknown.current = true;
      toast.error(apiErrorMessage(error, "Impossibile registrare la vendita"));
    } finally {
      setManualSaving(false);
    }
  };

  const undoLastManualSale = async () => {
    if (!lastManualSale?.id || manualUndoing) return;
    if (!window.confirm(`Annullare l'ultima vendita manuale (${lastManualSale.codice}, ${formatEur(lastManualSale.importo)})?`)) return;
    setManualUndoing(true);
    try {
      await api.post(`/vendite/manuale/${lastManualSale.id}/annulla`);
      await Promise.all([load(), loadLastManualSale()]);
      toast.success("Ultima vendita manuale annullata e scorte ripristinate");
    } catch (error) {
      toast.error(apiErrorMessage(error, "Impossibile annullare la vendita manuale"));
    } finally {
      setManualUndoing(false);
    }
  };

  const del = async (id) => {
    if (!window.confirm("Eliminare?")) return;
    await api.delete(`/vendite/${id}`);
    toast.success("Eliminata");
    load();
  };

  const lookupPrezzo = async () => {
    if (!form.codice) return;
    try {
      const r = await api.get("/prodotti", { params: { q: form.codice } });
      const p = (r.data || []).find(x => x.codice === form.codice);
      if (p) setForm(f => ({ ...f, descrizione: p.descrizione, importo: p.prezzo * (f.quantita || 1) }));
    } catch (err) {
      console.error("lookupPrezzo failed:", err);
    }
  };

  const tot = totals.importo;
  const pezzi = totals.pezzi;

  const submitBulk = async () => {
    if (bulkBusy.current || bulkImporting || bulkUndoing) return;
    if (bulkRows.some(r => !r.codice.trim() || !Number.isSafeInteger(r.quantita) || r.quantita <= 0)) {
      return toast.error("Correggi le righe incomplete o le quantità: sono ammessi solo interi positivi");
    }
    if (rowsWithStatus.some(r => ["stock insufficiente", "data non valida"].includes(r._stato))) {
      return toast.error("Caricamento bloccato: correggi le date o la giacenza insufficiente");
    }
    const righe = bulkRows;
    if (!righe.length) {
      if (bulkExcludedRows.length) {
        return toast.info(`Nessuna vendita da aggiornare: ${bulkExcludedRows.length} riepiloghi di categoria esclusi`);
      }
      return toast.error("Nessuna riga valida");
    }
    const excludedCount = bulkExcludedRows.length;
    bulkBusy.current = true;
    setBulkImporting(true);
    try {
      const payload = { canale: bulkCanale, pagamento: bulkPagamento, righe: righe.map(x => ({ data: x.data, codice: x.codice, descrizione: x.descrizione, quantita: x.quantita, importo: x.importo })) };
      bulkRequest.current = getOrCreateBulkRequest(payload, bulkRequest.current);
      const r = await api.post("/vendite/bulk", { ...payload, idempotency_key: bulkRequest.current.key });
      bulkRequest.current = null;
      clearPendingBulkRequest();
      setBulkResult(r.data);
      if (r.data.batch_id) setLastBulkImport({ id: r.data.batch_id, ...r.data, status: "active" });
      setBulkText("");
      setBulkRows([]);
      setBulkExcludedRows([]);
      await Promise.all([load(), loadProducts()]);
      const excludedMessage = excludedCount ? `, ${excludedCount} riepiloghi esclusi` : "";
      toast.success(`Bulk: ${r.data.inseriti} inserite, ${r.data.saltati} saltate${excludedMessage}`);
    } catch (e) {
      toast.error(apiErrorMessage(e, "Errore bulk"));
    } finally {
      bulkBusy.current = false;
      setBulkImporting(false);
    }
  };

  const undoLastBulkImport = async () => {
    if (!lastBulkImport?.id || bulkUndoing || bulkImporting) return;
    const count = lastBulkImport.inseriti || 0;
    if (!window.confirm(`Annullare l'ultimo caricamento di ${count} vendite? Le quantità di magazzino verranno ripristinate.`)) return;
    setBulkUndoing(true);
    try {
      const r = await api.post(`/vendite/bulk/${lastBulkImport.id}/annulla`);
      setBulkResult(null);
      await Promise.all([load(), loadLastBulkImport(), loadProducts()]);
      toast.success(`Caricamento annullato: ${r.data.rimossi} vendite rimosse e scorte ripristinate`);
    } catch (error) {
      toast.error(apiErrorMessage(error, "Impossibile annullare il caricamento"));
    } finally {
      setBulkUndoing(false);
    }
  };

  // Ri-parsing automatico quando cambia testo o data default
  useEffect(() => {
    const parsed = parseBulkSales(bulkText, bulkData);
    setBulkRows(parsed.rows);
    setBulkExcludedRows(parsed.excludedRows);
  }, [bulkText, bulkData]);

  // Aggregate quantities across all rows for the same product before
  // calculating the inventory forecast shown to the operator.
  const bulkRequiredByCode = useMemo(() => {
    const required = new Map();
    for (const row of bulkRows) {
      const code = String(row.codice || "").trim();
      if (!code || !Number.isSafeInteger(row.quantita) || row.quantita <= 0) continue;
      required.set(code, (required.get(code) || 0) + row.quantita);
    }
    return required;
  }, [bulkRows]);

  // Informational snapshot: the backend remains authoritative at commit time.
  const rowsWithStatus = useMemo(() => bulkRows.map(r => {
    const code = String(r.codice || "").trim();
    const product = prodMap.get(code);
    const rawStock = product?.giacenza_negozio;
    const available = rawStock != null && Number.isFinite(Number(rawStock))
      ? Number(rawStock) : null;
    const requested = bulkRequiredByCode.get(code) || 0;
    const projected = available == null ? null : available - requested;
    const validQuantity = Number.isSafeInteger(r.quantita) && r.quantita > 0 &&
      Number.isSafeInteger(requested);
    const validDate = /^\d{4}-\d{2}-\d{2}$/.test(String(r.data || "")) &&
      !Number.isNaN(Date.parse(r.data)) &&
      new Date(`${r.data}T12:00:00Z`).toISOString().slice(0, 10) === r.data;
    const stato = !code ? "vuoto"
      : !product ? "sconosciuto"
      : !validQuantity ? "qta non valida"
      : !validDate ? "data non valida"
      : projected != null && projected < 0 ? "stock insufficiente"
      : r.importo <= 0 ? "importo zero"
      : "ok";
    return { ...r, _known: Boolean(product), _stato: stato,
      _stock: available, _stockProjected: projected, _requested: requested };
  }), [bulkRows, bulkRequiredByCode, prodMap]);
  const bulkTotals = useMemo(() => rowsWithStatus.reduce((acc, row) => {
    if (row.quantita > 0) acc.pezzi += row.quantita;
    if (row.importo > 0) acc.importo += row.importo;
    return acc;
  }, { pezzi: 0, importo: 0 }), [rowsWithStatus]);

  const updateBulkRow = (i, field, val) => {
    setBulkRows(rs => rs.map((r, idx) => idx === i ? { ...r, [field]: val } : r));
  };
  const removeBulkRow = (i) => {
    setBulkRows(rs => rs.filter((_, idx) => idx !== i));
  };
  const clearBulk = () => {
    if (bulkRequest.current || hasPendingBulkRequest()) {
      if (!window.confirm("Esiste un caricamento BULK con esito incerto. Prima di abbandonarlo verifica l'ultimo batch: un nuovo invio potrebbe scaricare nuovamente i pezzi. Confermi di creare una nuova operazione?")) return;
      bulkRequest.current = null;
      clearPendingBulkRequest();
    }
    setBulkRows([]);
    setBulkExcludedRows([]);
    setBulkText("");
    setBulkResult(null);
  };

  const previewCsv = async (file, defaultPayment = csvPag) => {
    if (!file) return;
    setCsvPreviewing(true);
    setCsvPreview(null);
    setCsvColumnDecisions({});
    setCsvResult(null);
    const fd = new FormData();
    fd.append("file", file);
    try {
      const { data: j } = await api.post("/vendite/preview-csv-vending", fd, {
        params: { pagamento: defaultPayment },
      });
      setCsvPreview(j);
      if (!j.righe) toast.info("Nessuna nuova vendita da importare");
    } catch (err) {
      setCsvFile(null);
      if (csvRef.current) csvRef.current.value = "";
      toast.error(apiErrorMessage(err, "Impossibile leggere il CSV"));
    } finally {
      setCsvPreviewing(false);
    }
  };

  const selectCsv = (e) => {
    const file = e.target.files?.[0] || null;
    setCsvFile(file);
    if (file) previewCsv(file);
  };

  const changeCsvDefaultPayment = (value) => {
    setCsvPag(value);
    if (csvFile) previewCsv(csvFile, value);
  };

  const clearCsv = () => {
    setCsvFile(null);
    setCsvPreview(null);
    setCsvColumnDecisions({});
    if (csvRef.current) csvRef.current.value = "";
  };

  const uploadCsv = async (mode = null) => {
    if (!csvFile || !csvPreview?.contabilita_csv?.righe || csvUndoing || csvBusy.current) return;
    const token = mode === "debit" ? csvPreview.conferma_giacenza_token : null;
    const refill = mode === "refill" ? csvPreview.riconcilia_ricarica : null;
    const columns = mode === "columns" ? csvPreview.riconcilia_colonne : null;
    if (!csvPreview.importabile && !token && !refill && !columns) return;
    if (columns) {
      if (columns.colonne.some(item => !csvColumnDecisions[item.colonna])) return;
      const summary = columns.colonne.map(item => `${item.colonna}: ${item.vendite} ${item.vendite === 1 ? "vendita" : "vendite"} ${csvColumnDecisions[item.colonna] === "DA_SCALARE" ? "da scalare" : "già comprese nella giacenza"}`).join("\n");
      if (!window.confirm(`Confermi la riconciliazione?\n${summary}\nLe altre vendite nuove saranno scalate normalmente. La decisione resterà registrata nell'import.`)) return;
    }
    if (mode === "debit" && (!token || !window.confirm(`Confermi sotto la tua responsabilità? Le vendite antecedenti al conteggio fisico (${csvPreview.colonne_vendite_precedenti_alla_giacenza.join(", ")}) saranno registrate, contabilizzate e SCALATE dalla giacenza come tutte le altre. Se erano già comprese nel conteggio, potresti avere una giacenza teorica inferiore a quella reale. Verifica e rettifica durante la ricarica.`))) return;
    let presentiPrima = null;
    if (refill) {
      const entered = window.prompt(`Quanti pezzi erano fisicamente nella colonna ${refill.colonna} prima di aggiungerne ${refill.pezzi_caricati}? Inserisci il numero contato prima della ricarica.`);
      if (entered === null) return;
      presentiPrima = Number(entered.trim());
      if (!Number.isInteger(presentiPrima) || entered.trim() === "" || presentiPrima !== refill.presenti_prima) {
        toast.error(`Il conteggio deve corrispondere ai ${refill.presenti_prima} pezzi registrati prima della ricarica. Nessun dato modificato.`);
        return;
      }
      if (!window.confirm(`Confermi che ${presentiPrima} pezzi erano fisicamente in ${refill.colonna} prima di aggiungerne ${refill.pezzi_caricati}? La vendita precedente sarà registrata senza un secondo scarico; le altre vendite nuove saranno scalate.`)) return;
    }
    csvBusy.current = true;
    setCsvImporting(true);
    const fd = new FormData();
    fd.append("file", csvFile);
    try {
      const { data: j } = await api.post("/vendite/import-csv-vending", fd, {
        params: { pagamento: csvPag, ...(token ? { conferma_giacenza_token: token } : {}),
          ...(refill ? { riconcilia_ricarica_token: refill.token, presenti_prima_ricarica: presentiPrima } : {}),
          ...(columns ? { riconcilia_colonne_token: columns.token, riconcilia_colonne_scelte: JSON.stringify(csvColumnDecisions) } : {}) },
      });
      setCsvResult(j);
      if (j.batch_id) setLastCsvImport({ id: j.batch_id, ...j, status: "active" });
      toast.success(j.inseriti
        ? `CSV vending: ${j.inseriti} vendite importate, ${j.righe_da_scalare || 0} applicate alla giacenza; registro contabile aggiornato`
        : "Nessuna nuova vendita; il registro contabile non contiene duplicati"
      );
      clearCsv();
      await load();
    } catch (err) {
      toast.error(apiErrorMessage(err, "Errore import CSV"));
    } finally {
      csvBusy.current = false;
      setCsvImporting(false);
    }
  };

  const undoLastCsvImport = async () => {
    if (!lastCsvImport?.id || csvUndoing || csvImporting) return;
    const count = lastCsvImport.inseriti || 0;
    if (!window.confirm(`Annullare l'ultimo CSV di ${count} vendite? Verranno ripristinate scorte vending e cassa contanti.`)) return;
    setCsvUndoing(true);
    try {
      const r = await api.post(`/vendite/csv/${lastCsvImport.id}/annulla`);
      setCsvResult(null);
      await Promise.all([load(), loadLastCsvImport()]);
      toast.success(`CSV annullato: ${r.data.rimossi} vendite rimosse e valori ripristinati`);
    } catch (error) {
      toast.error(apiErrorMessage(error, "Impossibile annullare il CSV"));
    } finally {
      setCsvUndoing(false);
    }
  };

  return (
    <Layout title="Vendite giornaliere" subtitle={`Registrazioni del ${giorno}`}>
      {/* Tab switcher */}
      <div className="flex gap-1 border-b border-slate-200 mb-6">
        {[
          { k: "manuale", l: "Inserimento manuale" },
          { k: "bulk", l: "Bulk paste da Excel" },
          { k: "csv", l: "Importa CSV Vending" },
        ].map(t => (
          <button
            key={t.k}
            data-testid={`vend-tab-${t.k}`}
            onClick={() => setTab(t.k)}
            className={`px-4 py-2.5 text-sm font-medium border-b-2 transition-colors -mb-px ${
              tab === t.k ? "border-slate-900 text-slate-900" : "border-transparent text-slate-500 hover:text-slate-800"
            }`}
          >
            {t.l}
          </button>
        ))}
      </div>

      {tab === "manuale" && (
      <Card className="p-4 mb-6">
        <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-7 gap-3">
          <input data-testid="vend-data" type="date" value={form.data} onChange={e => setForm({...form, data: e.target.value})} className="border rounded-md px-3 py-2 text-sm" />
          <input data-testid="vend-codice" placeholder="Codice" value={form.codice} onChange={e => setForm({...form, codice: e.target.value})} onBlur={lookupPrezzo} className="border rounded-md px-3 py-2 text-sm font-mono" />
          <input data-testid="vend-desc" placeholder="Descrizione" value={form.descrizione} onChange={e => setForm({...form, descrizione: e.target.value})} className="border rounded-md px-3 py-2 text-sm col-span-2" />
          <input data-testid="vend-qta" type="number" placeholder="Qta" value={form.quantita} onChange={e => {
            const quantita = parseInt(e.target.value) || 1;
            const product = prodMap.get(form.codice);
            setForm({...form, quantita, importo: product ? product.prezzo * quantita : form.importo});
          }} className="border rounded-md px-3 py-2 text-sm font-mono" />
          <input data-testid="vend-importo" type="number" step="0.01" placeholder="Importo €" value={form.importo} onChange={e => setForm({...form, importo: parseFloat(e.target.value) || 0})} className="border rounded-md px-3 py-2 text-sm font-mono" />
          <button data-testid="vend-save-btn" onClick={save} disabled={manualUndoing || manualSaving} aria-busy={manualSaving} className="bg-slate-900 text-white rounded-md px-4 py-2 text-sm hover:bg-slate-800 transition-colors disabled:opacity-60 col-span-2 md:col-span-1">{manualSaving ? "Registrazione…" : "Registra"}</button>
        </div>
        <div className="mt-3 grid grid-cols-2 gap-3 md:max-w-2xl">
          <select data-testid="vend-canale" value={form.canale} onChange={e => setForm({...form, canale: e.target.value, colonna: e.target.value === "VENDING" ? form.colonna : ""})} className="border rounded-md px-3 py-2 text-sm">
            <option>NEGOZIO</option><option>VENDING</option>
          </select>
          <select data-testid="vend-pagamento" value={form.pagamento} onChange={e => setForm({...form, pagamento: e.target.value})} className="border rounded-md px-3 py-2 text-sm">
            <option>CONTANTI</option><option>CARTE</option><option>PAGOBANCOMAT</option><option>POS</option><option>SATISPAY</option><option>ALTRO</option>
          </select>
          {form.canale === "VENDING" && (
            <select
              data-testid="vend-colonna"
              value={form.colonna}
              onChange={e => {
                const column = vendingColumns.find(item => item.colonna === e.target.value);
                setForm(current => ({
                  ...current,
                  colonna: e.target.value,
                  codice: column?.codice || current.codice,
                  descrizione: column?.descrizione || current.descrizione,
                  importo: column?.codice && prodMap.get(column.codice)
                    ? prodMap.get(column.codice).prezzo * (current.quantita || 1)
                    : current.importo,
                }));
              }}
              className="col-span-2 rounded-md border px-3 py-2 text-sm"
            >
              <option value="">Seleziona colonna Vending…</option>
              {vendingColumns.map(column => (
                <option key={column.id} value={column.colonna}>
                  {column.colonna} · {column.codice} · {column.descrizione} ({column.giacenza} pz)
                </option>
              ))}
            </select>
          )}
        </div>
        <UndoLastPanel
          testId="manual-last-sale"
          title={lastManualSale === undefined
            ? "Verifica dell'ultima vendita…"
            : lastManualSale
              ? `Ultima vendita manuale: ${lastManualSale.codice} · ${formatEur(lastManualSale.importo)}`
              : "Nessuna vendita manuale annullabile"}
          createdAt={lastManualSale?.created_at}
          description={lastManualSale
            ? "Annulla la vendita, ripristina la scorta e conserva lo storno nel registro audit."
            : "Il comando sarà disponibile dopo la prossima vendita manuale."}
          buttonLabel="Annulla ultima vendita"
          busy={manualUndoing}
          disabled={!lastManualSale}
          onUndo={undoLastManualSale}
        />
      </Card>
      )}

      {tab === "bulk" && (
      <Card className="p-6 mb-6">
        <h2 className="font-heading font-black text-lg mb-1">Bulk paste da Excel/CSV</h2>
        <p className="text-sm text-slate-600 mb-4">
          Incolla righe copiate da Excel — 3 formati supportati:<br/>
          <span className="inline-block mt-1">1. Colonne su una riga (TAB / <code>;</code> / <code>,</code>): <code className="text-xs bg-slate-100 px-1.5 py-0.5 rounded">data · codice · descrizione · qtà · importo</code> o <code className="text-xs bg-slate-100 px-1.5 py-0.5 rounded">codice · descrizione · qtà · importo</code></span><br/>
          <span className="inline-block mt-1">2. <b>Formato verticale</b> (una cella per riga, blocchi da 4): <code className="text-xs bg-slate-100 px-1.5 py-0.5 rounded">codice ↵ descrizione ↵ qtà ↵ importo</code></span>
        </p>
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3 mb-3">
          <input data-testid="bulk-data" type="date" value={bulkData} onChange={e => setBulkData(e.target.value)} className="border rounded-md px-3 py-2 text-sm" />
          <select data-testid="bulk-canale" value={bulkCanale} onChange={e => setBulkCanale(e.target.value)} className="border rounded-md px-3 py-2 text-sm">
            <option>NEGOZIO</option>
          </select>
          <select data-testid="bulk-pagamento" value={bulkPagamento} onChange={e => setBulkPagamento(e.target.value)} className="border rounded-md px-3 py-2 text-sm">
            <option>CONTANTI</option><option>POS</option><option>SATISPAY</option><option>ALTRO</option>
          </select>
          <button
            type="button"
            data-testid="bulk-submit"
            onClick={submitBulk}
            disabled={!bulkText.trim() || bulkImporting || bulkUndoing}
            aria-busy={bulkImporting}
            className="inline-flex items-center justify-center gap-2 bg-slate-900 text-white rounded-md px-4 py-2 text-sm hover:bg-slate-800 transition-colors disabled:cursor-not-allowed disabled:opacity-60"
          >
            <ArrowClockwise size={17} className={bulkImporting ? "animate-spin" : ""} aria-hidden="true" />
            {bulkImporting ? "Aggiornamento…" : "Aggiorna vendite"}
          </button>
        </div>
        <textarea
          data-testid="bulk-text"
          value={bulkText}
          onChange={e => setBulkText(e.target.value)}
          rows={8}
          placeholder="AMMS338	WINSTON BLUE*AST20	5	29.00&#10;AMMS20659	TEREA AZURE	2	11.00&#10;..."
          className="w-full border border-slate-300 rounded-md px-3 py-2 text-sm font-mono"
        />

        {bulkExcludedRows.length > 0 && (
          <div data-testid="bulk-excluded-summaries" className="mt-3 rounded-md border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
            <b>{bulkExcludedRows.length} {bulkExcludedRows.length === 1 ? "riepilogo di categoria escluso" : "riepiloghi di categoria esclusi"}.</b>{" "}
            Queste righe non verranno registrate né sottratte dal magazzino.
          </div>
        )}

        <div data-testid="bulk-live-total" className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-md border border-emerald-200 bg-emerald-50 px-4 py-3">
          <div>
            <div className="text-xs font-black uppercase tracking-wider text-emerald-800">Totale live</div>
            <div className="mt-0.5 text-xs text-emerald-700">Si aggiorna mentre modifichi quantità, importi o righe.</div>
          </div>
          <div className="flex items-baseline gap-4 tabular-nums">
            <span className="text-sm font-bold text-emerald-800">{formatNum(bulkTotals.pezzi)} PZ</span>
            <span className="font-heading text-2xl font-black text-emerald-900">{formatEur(bulkTotals.importo)}</span>
          </div>
        </div>

        {rowsWithStatus.length > 0 && (
          <div className="mt-4">
            <div className="flex items-baseline justify-between mb-2 gap-2 flex-wrap">
              <h3 className="font-heading font-black text-base">Anteprima <span className="text-slate-400 font-normal">({rowsWithStatus.length} righe)</span></h3>
              <div className="flex items-center gap-3">
                <div className="flex gap-2 text-xs">
                  <Badge tone="ok">OK {rowsWithStatus.filter(r => r._stato === "ok").length}</Badge>
                  <Badge tone="error">Sconosciuto {rowsWithStatus.filter(r => r._stato === "sconosciuto").length}</Badge>
                  <Badge tone="warning">Errori {rowsWithStatus.filter(r => !["ok", "sconosciuto"].includes(r._stato)).length}</Badge>
                </div>
                <button data-testid="bulk-clear-all" onClick={clearBulk} className="text-red-600 hover:text-red-800 flex items-center gap-1 text-xs font-bold uppercase tracking-wider">
                  <Trash size={14} /> Svuota tutto
                </button>
              </div>
            </div>
            <div className="border border-slate-200 rounded-md overflow-auto max-h-[500px]">
              <table className="data-table w-full min-w-[1000px]">
                <thead>
                  <tr>
                    <th>#</th><th>Data</th><th>Codice</th><th className="wrap">Descrizione</th>
                    <th className="text-right">Qtà</th><th className="text-right">Scorta</th><th className="text-right">Prevista</th><th className="text-right">Importo</th><th>Stato</th><th></th>
                  </tr>
                </thead>
                <tbody>
                  {rowsWithStatus.map((r, i) => {
                    const rowClass = r._stato === "sconosciuto" ? "bg-red-50" : r._stato === "ok" ? "" : "bg-amber-50";
                    const tone = r._stato === "ok" ? "ok" : r._stato === "sconosciuto" ? "error" : "warning";
                    const label = r._stato === "ok" ? "OK" : r._stato === "sconosciuto" ? "NON TROVATO" : r._stato.toUpperCase();
                    return (
                      <tr key={r._uid} className={rowClass} data-testid={`bulk-preview-row-${i}`}>
                        <td className="font-mono text-xs text-slate-400">{i + 1}</td>
                        <td className="font-mono text-xs">{r.data}</td>
                        <td>
                          <input
                            data-testid={`bulk-row-${i}-codice`}
                            value={r.codice}
                            onChange={e => updateBulkRow(i, "codice", e.target.value)}
                            className={`border rounded-md px-2 py-1 text-sm font-mono w-28 ${r._stato === "sconosciuto" ? "border-red-300 bg-white" : "border-slate-200 bg-white"}`}
                          />
                        </td>
                        <td className="wrap">
                          <input value={r.descrizione} onChange={e => updateBulkRow(i, "descrizione", e.target.value)} className="border border-slate-200 rounded-md px-2 py-1 text-sm w-full bg-white" />
                        </td>
                        <td className="text-right">
                          <input data-testid={`bulk-row-${i}-quantita`} type="number" min={0} value={r.quantita} onChange={e => updateBulkRow(i, "quantita", parseBulkQuantity(e.target.value))} className="border border-slate-200 rounded-md px-2 py-1 text-sm font-mono w-16 text-right bg-white" />
                        </td>
                        <td className="text-right tabular-nums">{r._stock == null ? "—" : formatNum(r._stock)}</td>
                        <td data-testid={`bulk-row-${i}-projected`} className={`text-right tabular-nums font-semibold ${r._stockProjected != null && r._stockProjected < 0 ? "text-red-700" : ""}`}>
                          {r._stockProjected == null ? "—" : formatNum(r._stockProjected)}
                        </td>
                        <td className="text-right">
                          <input data-testid={`bulk-row-${i}-importo`} type="number" step="0.01" min={0} value={r.importo} onChange={e => updateBulkRow(i, "importo", parseFloat(e.target.value) || 0)} className="border border-slate-200 rounded-md px-2 py-1 text-sm font-mono w-20 text-right bg-white" />
                        </td>
                        <td>{r._stock ?? "—"}</td><td>{r._after ?? "—"}{r._duplicates > 1 && <small> · {r._duplicates} righe aggregate</small>}</td><td><Badge tone={tone}>{label}</Badge></td>
                        <td className="text-right">
                          <button data-testid={`bulk-del-${i}`} onClick={() => removeBulkRow(i)} className="text-red-600 hover:text-red-800" title="Elimina riga">
                            <Trash size={14} />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="text-xs text-slate-500 mt-2">
              La giacenza prevista somma tutte le righe dello stesso codice: è una stima basata sulla scorta caricata nella pagina. Il backend ricontrolla lo stock al momento della registrazione. Puoi modificare un codice, eliminare singole righe o svuotare tutto.
            </p>
          </div>
        )}

        {bulkResult && (
          <div className="mt-3 text-sm bg-slate-50 border border-slate-200 rounded-md p-3">
            <span className="font-bold text-emerald-700">{bulkResult.inseriti}</span> inserite · <span className="text-slate-600">{bulkResult.saltati}</span> saltate
            {bulkResult.errori?.length > 0 && (
              <details className="mt-2"><summary className="text-red-600 cursor-pointer">Errori ({bulkResult.errori.length})</summary>
                <ul className="text-xs mt-2">{bulkResult.errori.slice(0, 20).map((e, i) => <li key={`br-${e.riga}-${i}`}>Riga {e.riga}: {e.errore}</li>)}</ul>
              </details>
            )}
          </div>
        )}

        <UndoLastPanel
          testId="bulk-last-import"
          title={lastBulkImport === undefined
            ? "Verifica dell'ultimo caricamento…"
            : lastBulkImport
              ? `Ultimo caricamento: ${formatNum(lastBulkImport.inseriti || 0)} ${(lastBulkImport.inseriti || 0) === 1 ? "vendita" : "vendite"}`
              : "Nessun caricamento annullabile"}
          createdAt={lastBulkImport?.created_at}
          description={lastBulkImport
            ? "Rimuove solo questo invio e ripristina le scorte."
            : "Il comando sarà disponibile dopo il prossimo caricamento. I caricamenti precedenti all'aggiornamento non possono essere annullati in blocco in sicurezza."}
          buttonLabel="Annulla ultimo caricamento"
          busy={bulkUndoing}
          disabled={!lastBulkImport || bulkImporting}
          onUndo={undoLastBulkImport}
        />
      </Card>
      )}

      {tab === "csv" && (
      <Card className="p-6 mb-6">
        <h2 className="font-heading font-black text-lg mb-1">Importa CSV distributore vending</h2>
        <p className="text-sm text-slate-600 mb-4">
          Carica il file CSV esportato dal distributore. Colonne riconosciute (case-insensitive, separatore <code>,</code> <code>;</code> o TAB):<br/>
          <code className="text-xs bg-slate-100 px-1.5 py-0.5 rounded">data · nome prodotto · prezzo · colonna · codice AAMS · categoria · pagamento</code>
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <label className="text-xs text-slate-500">
            Pagamento predefinito se assente
          </label>
          <select data-testid="csv-pag" value={csvPag} onChange={e => changeCsvDefaultPayment(e.target.value)} disabled={csvPreviewing || csvImporting || csvUndoing} className="border rounded-md px-3 py-2 text-sm">
            <option>CONTANTI</option><option>POS</option><option>SATISPAY</option><option>ALTRO</option>
          </select>
          <input ref={csvRef} data-testid="csv-file" type="file" accept=".csv,text/csv" onChange={selectCsv} disabled={csvPreviewing || csvImporting || csvUndoing} className="text-sm" />
          {csvPreviewing && <span className="text-sm text-slate-500">Analisi file…</span>}
        </div>
        {csvPreview && (
          <div data-testid="csv-preview" className="mt-4 rounded-md border border-slate-200 bg-slate-50 p-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="font-bold text-slate-900">Nuove vendite riconosciute: {formatNum(csvPreview.righe)}</div>
                <div className="mt-1 text-sm text-slate-600">
                  {formatEur(csvPreview.totale)} · dal {csvPreview.data_da || "—"} al {csvPreview.data_a || "—"}
                </div>
                {csvPreview.ultima_vendita_excel && (
                  <div className="mt-1 text-xs text-slate-500">
                    Dopo l'ultima vendita Excel del {new Date(csvPreview.ultima_vendita_excel).toLocaleString("it-IT")} · {formatNum(csvPreview.righe_storico_excel || 0)} righe storiche escluse
                  </div>
                )}
                <div className="mt-1 text-xs text-slate-500">
                  Già importate da CSV: {formatNum(csvPreview.righe_csv_gia_importate || 0)} · nuove vendite da scalare: {formatNum(csvPreview.conferma_giacenza_token ? csvPreview.righe : (csvPreview.righe_da_scalare || 0) + (csvPreview.riconcilia_colonne?.colonne || []).reduce((total, item) => total + (csvColumnDecisions[item.colonna] === "DA_SCALARE" ? item.vendite : 0), 0))}
                </div>
              </div>
              <div className="flex gap-2">
                <button data-testid="csv-cancel" onClick={clearCsv} disabled={csvImporting || csvUndoing} className="rounded-md border border-slate-300 bg-white px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-40">Annulla</button>
                <button data-testid="csv-confirm" onClick={() => uploadCsv()} disabled={csvImporting || csvUndoing || !csvPreview.contabilita_csv?.righe || !csvPreview.importabile} className="rounded-md bg-slate-900 px-4 py-2 text-sm font-bold text-white hover:bg-slate-800 disabled:opacity-40">
                  {csvImporting ? "Aggiornamento…" : csvPreview.righe ? "Conferma vendite e contabilità" : "Allinea solo contabilità"}
                </button>
                {!csvPreview.importabile && csvPreview.conferma_giacenza_token && (
                  <button data-testid="csv-confirm-override" onClick={() => uploadCsv("debit")} disabled={csvImporting || csvUndoing || !csvPreview.contabilita_csv?.righe} className="rounded-md bg-amber-700 px-4 py-2 text-sm font-bold text-white hover:bg-amber-800 disabled:opacity-40">Conferma comunque</button>
                )}
                {!csvPreview.importabile && csvPreview.riconcilia_ricarica && (
                  <button data-testid="csv-confirm-refill" onClick={() => uploadCsv("refill")} disabled={csvImporting || csvUndoing || !csvPreview.contabilita_csv?.righe} className="rounded-md bg-blue-700 px-4 py-2 text-sm font-bold text-white hover:bg-blue-800 disabled:opacity-40">Riconcilia ricarica</button>
                )}
                {!csvPreview.importabile && csvPreview.riconcilia_colonne && (
                  <button data-testid="csv-confirm-columns" onClick={() => uploadCsv("columns")}
                    disabled={csvImporting || csvUndoing || !csvPreview.contabilita_csv?.righe || csvPreview.riconcilia_colonne.colonne.some(item => !csvColumnDecisions[item.colonna])}
                    className="rounded-md bg-blue-700 px-4 py-2 text-sm font-bold text-white hover:bg-blue-800 disabled:opacity-40">Importa con riconciliazione</button>
                )}
              </div>
            </div>
            {!csvPreview.importabile && csvPreview.riconcilia_colonne && (
              <div className="mt-4 rounded-md border border-blue-200 bg-blue-50 p-4 text-sm text-slate-900">
                <div className="font-bold">Riconcilia le vendite precedenti all’aggiornamento della giacenza</div>
                <p className="mt-1 text-slate-700">Per ogni colonna indica se la giacenza mostrata comprende già queste vendite. Se sì, non saranno scalate di nuovo; se no, saranno scalate ora. Controlla la giacenza fisica o il conteggio fatto all’aggiornamento prima di scegliere.</p>
                {csvPreview.riconcilia_colonne.colonne.map(item => (
                  <label key={item.colonna} className="mt-3 flex flex-wrap items-center gap-2">
                    <span className="font-semibold">{item.colonna}: {item.vendite} {item.vendite === 1 ? "vendita" : "vendite"} · giacenza attuale {item.giacenza}</span>
                    <select data-testid={`csv-column-decision-${item.colonna}`} value={csvColumnDecisions[item.colonna] || ""}
                      onChange={event => setCsvColumnDecisions(previous => ({ ...previous, [item.colonna]: event.target.value }))}
                      disabled={csvImporting || csvUndoing} className="rounded-md border border-slate-300 bg-white px-2 py-1">
                      <option value="">Scegli dopo la verifica</option>
                      <option value="GIA_COMPRESA">Già comprese nella giacenza: non scalare</option>
                      <option value="DA_SCALARE">Non comprese: scala ora</option>
                    </select>
                  </label>
                ))}
              </div>
            )}
            <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
              <span className="font-bold uppercase tracking-wider text-slate-500">Pagamenti rilevati</span>
              {Object.entries(csvPreview.pagamenti || {}).map(([payment, count]) => (
                <Badge key={payment} tone={payment === "CONTANTI" ? "ok" : "info"}>
                  {payment}: {formatNum(count)} · {formatEur(csvPreview.importi_pagamenti?.[payment] || 0)}
                </Badge>
              ))}
            </div>
            <div className="mt-3 rounded-md border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-900">
              Contabilità completa del CSV: {formatNum(csvPreview.contabilita_csv?.righe || 0)} movimenti · {formatEur(csvPreview.contabilita_csv?.totale || 0)}.
              Verrà aggiornata insieme alle vendite, usando i totali completi del file.
            </div>
            {csvPreview.vendite?.length > 0 && (
              <div className="mt-4 max-h-80 overflow-auto rounded-md border border-slate-200 bg-white">
                <table className="w-full min-w-[760px] text-sm">
                  <thead className="sticky top-0 bg-slate-100 text-left text-xs uppercase tracking-wider text-slate-500">
                    <tr>
                      <th className="px-3 py-2">Data e ora</th>
                      <th className="px-3 py-2">Prodotto</th>
                      <th className="px-3 py-2">Codice</th>
                      <th className="px-3 py-2">Colonna</th>
                      <th className="px-3 py-2 text-right">Prezzo</th>
                      <th className="px-3 py-2">Pagamento</th>
                      <th className="px-3 py-2">Effetto giacenza</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {csvPreview.vendite.map((sale, index) => (
                      <tr key={`${sale.riga}-${index}`} data-testid={`csv-preview-row-${index}`}>
                        <td className="whitespace-nowrap px-3 py-2 font-mono text-xs">{new Date(sale.data).toLocaleString("it-IT")}</td>
                        <td className="px-3 py-2">{sale.nome || "—"}</td>
                        <td className="whitespace-nowrap px-3 py-2 font-mono text-xs">{sale.codice || "—"}</td>
                        <td className="whitespace-nowrap px-3 py-2 font-mono text-xs">{sale.colonna || "—"}</td>
                        <td className="whitespace-nowrap px-3 py-2 text-right font-mono">{formatEur(sale.prezzo)}</td>
                        <td className="whitespace-nowrap px-3 py-2">{sale.pagamento}</td>
                        <td className="whitespace-nowrap px-3 py-2 text-xs">
                          {sale.scala_giacenza ? "Scala 1 pezzo" : csvPreview.riconcilia_colonne && sale.giacenza_motivo === "RIFERIMENTO_GIACENZA_NON_FISICO" && csvColumnDecisions[sale.colonna] ? (csvColumnDecisions[sale.colonna] === "DA_SCALARE" ? "Riconcilia: scala 1 pezzo" : "Riconcilia: già compresa nella giacenza") : csvPreview.riconcilia_ricarica?.event_key === sale.csv_event_key ? "Riconcilia: già compresa prima della ricarica" : csvPreview.conferma_giacenza_token && sale.giacenza_motivo === "VENDITA_PRECEDENTE_AL_CONTEGGIO_FISICO" ? "Conferma: scala 1 pezzo" : "Bloccata: verifica giacenza"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {csvPreview.righe === 0 && (
              <div className="mt-4 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
                Nessuna nuova vendita: tutte le righe sono già presenti nello storico Excel o in un precedente CSV.
              </div>
            )}
            {!csvPreview.importabile && (
              <div className={`mt-4 rounded-md border px-3 py-2 text-sm ${csvPreview.conferma_giacenza_token || csvPreview.riconcilia_ricarica || csvPreview.riconcilia_colonne ? "border-amber-200 bg-amber-50 text-amber-900" : "border-red-200 bg-red-50 text-red-800"}`}>
                {csvPreview.riconcilia_colonne ? "Import in attesa della tua riconciliazione per le colonne indicate." : csvPreview.riconcilia_ricarica ? `Ricarica registrata in ${csvPreview.riconcilia_ricarica.colonna}: ${csvPreview.riconcilia_ricarica.presenti_prima} pezzi prima, ${csvPreview.riconcilia_ricarica.pezzi_caricati} aggiunti. Se il conteggio fisico prima della ricarica coincide, puoi importare la vendita precedente senza un secondo scarico.` : csvPreview.conferma_giacenza_token ? "Attenzione: puoi confermare comunque; tutte le nuove vendite saranno scalate dalla giacenza. Verifica eventuali differenze fisiche durante la ricarica." : "Import bloccato per proteggere la giacenza."}
                {csvPreview.colonne_senza_riferimento_giacenza?.length > 0 && <> Manca la data della rilevazione per: {csvPreview.colonne_senza_riferimento_giacenza.join(", ")}.</>}
                {csvPreview.colonne_riferimento_giacenza_ambiguo?.length > 0 && <> Ricarica o ripristino non dimostrano lo scarico delle vendite precedenti nelle colonne: {csvPreview.colonne_riferimento_giacenza_ambiguo.join(", ")}.</>}
                {csvPreview.colonne_vendite_precedenti_alla_giacenza?.length > 0 && <> Vendite antecedenti al conteggio fisico da riconciliare nelle colonne: {csvPreview.colonne_vendite_precedenti_alla_giacenza.join(", ")}.</>}
                {csvPreview.colonne_non_trovate?.length > 0 && <> Colonne non configurate: {csvPreview.colonne_non_trovate.join(", ")}.</>}
                {csvPreview.errori_giacenza?.length > 0 && <> Alcune vendite successive superano i pezzi disponibili.</>}
                {csvPreview.errori_giacenza_conferma?.map(item => <div key={item.colonna}>Colonna {item.colonna}: {item.vendite_da_scalare} scarichi richiesti, {item.giacenza ?? "non rilevati"} disponibili. Conferma non consentita.</div>)}
              </div>
            )}
            {csvPreview.errori?.length > 0 && (
              <div className="mt-3 text-xs text-red-700">{csvPreview.errori.length} righe con errori non verranno importate.</div>
            )}
          </div>
        )}
        {csvResult && (
          <div className="mt-3 text-sm bg-slate-50 border border-slate-200 rounded-md p-3">
            <span className="font-bold text-emerald-700">{csvResult.inseriti}</span> righe · saltate {csvResult.saltati} · delimitatore <code>{csvResult.delimitatore}</code>
            {csvResult.righe_confermate_con_scarico > 0 && <div className="mt-2 text-amber-800">Vendite confermate con scarico nonostante il warning: {csvResult.righe_confermate_con_scarico}. Verifica la giacenza fisica.</div>}
            <div className="mt-2 flex flex-wrap gap-2">
              {Object.entries(csvResult.pagamenti || {}).map(([payment, count]) => (
                <Badge key={payment} tone="info">
                  {payment}: {formatNum(count)} · {formatEur(csvResult.importi_pagamenti?.[payment] || 0)}
                </Badge>
              ))}
            </div>
            {csvResult.errori?.length > 0 && (
              <details className="mt-2"><summary className="text-red-600 cursor-pointer">Errori ({csvResult.errori.length})</summary>
                <ul className="text-xs mt-2">{csvResult.errori.slice(0, 20).map((e, i) => <li key={`cr-${e.riga}-${i}`}>Riga {e.riga}: {e.errore}</li>)}</ul>
              </details>
            )}
          </div>
        )}
        <UndoLastPanel
          testId="csv-last-import"
          title={lastCsvImport === undefined
            ? "Verifica dell'ultimo caricamento…"
            : lastCsvImport
              ? `Ultimo CSV Vending: ${formatNum(lastCsvImport.inseriti || 0)} ${(lastCsvImport.inseriti || 0) === 1 ? "vendita" : "vendite"}`
              : "Nessun caricamento CSV annullabile"}
          createdAt={lastCsvImport?.created_at}
          description={lastCsvImport
            ? "Ripristina vendite, scorte vending e cassa contanti di questo file."
            : "Il comando sarà disponibile dopo il prossimo CSV. I caricamenti precedenti all'aggiornamento non possono essere annullati in blocco in sicurezza."}
          buttonLabel="Annulla ultimo caricamento"
          busy={csvUndoing}
          disabled={!lastCsvImport || csvImporting}
          onUndo={undoLastCsvImport}
        />
      </Card>
      )}

      <div className="flex items-center justify-between mb-4">
        <div className="flex items-center gap-2">
          <label className="text-sm text-slate-600">Filtra giorno:</label>
          <input data-testid="vend-giorno-filter" type="date" value={giorno} onChange={e => setGiorno(e.target.value)} className="border rounded-md px-3 py-2 text-sm" />
        </div>
        <div className="flex gap-2 items-baseline">
          <Badge tone="info">{formatNum(pezzi)} pz</Badge>
          <span className="font-heading font-black text-xl text-slate-900">{formatEur(tot)}</span>
        </div>
      </div>

      {salesLoadError && <p role="alert" data-testid="vend-load-error" className="mb-4 rounded border border-red-300 bg-red-50 p-3 text-sm text-red-800">{salesLoadError}</p>}

      <Card className="overflow-hidden">
        <div className="overflow-x-auto">
          <table className="data-table w-full">
            <thead>
              <tr><th>Ora</th><th>Codice</th><th>Descrizione</th><th className="text-right">Qta</th><th className="text-right">Importo</th><th>Canale</th><th>Pagamento</th><th></th></tr>
            </thead>
            <tbody>
              {rows.map(r => (
                <tr key={r.id} data-testid={`vend-row-${r.id}`}>
                  <td className="font-mono text-xs text-slate-500">{r.data.slice(11, 16) || "—"}</td>
                  <td className="font-mono">{r.codice}</td>
                  <td className="max-w-sm truncate">{r.descrizione}</td>
                  <td className="font-mono text-right">{r.quantita}</td>
                  <td className="font-mono text-right font-semibold">{formatEur(r.importo)}</td>
                  <td><Badge tone={r.canale === "VENDING" ? "warning" : "info"}>{r.canale}</Badge></td>
                  <td className="text-xs">{r.pagamento}</td>
                  <td className="text-right">{(r.sorgente || "MANUALE") === "MANUALE" && <button onClick={() => del(r.id)} className="text-red-600 hover:text-red-800 text-xs" aria-label={`Elimina vendita ${r.codice}`}>✕</button>}</td>
                </tr>
              ))}
              {totals.righe > rows.length && <tr><td colSpan={8} className="text-center py-3 text-slate-500">Mostrate {rows.length} di {totals.righe} vendite. I totali includono tutte le vendite del giorno.</td></tr>}
              {rows.length === 0 && <tr><td colSpan={8} className="text-center py-8 text-slate-400">Nessuna vendita per {giorno}</td></tr>}
            </tbody>
          </table>
        </div>
      </Card>
    </Layout>
  );
}
