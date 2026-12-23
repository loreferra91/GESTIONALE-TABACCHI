import { useEffect, useState, useRef } from "react";
import Layout from "../components/Layout";
import { api, API, apiErrorMessage } from "../lib/api";
import { Card, Badge, formatNum } from "../components/UI";
import { toast } from "sonner";
import { UploadSimple, CheckCircle, WarningCircle, DownloadSimple, MagnifyingGlass } from "@phosphor-icons/react";
import ConfirmDialog from "../components/ConfirmDialog";

const DAY_MS = 24 * 60 * 60 * 1000;

const PARAMETER_GROUPS = [
  {
    title: "Riordino automatico",
    description: "Quando proporre un ordine e quanta scorta mantenere.",
    names: ["GIORNI_COPERTURA_MIN", "GIORNI_COPERTURA_TARGET", "AUTO_ORDER_FATTORE_SICUREZZA", "AUTO_ORDER_WEEKLY_FRIDAY", "AUTO_ORDER_LEAD_TIME_GG", "AUTO_ORDER_REVIEW_PERIOD_GG", "AUTO_ORDER_MAX_ETA_IMPORT_GG", "AUTO_ORDER_3_1_ENABLED", "AUTO_ORDER_ML_ENABLED", "AUTO_ORDER_FINESTRA_BREVE_GG", "AUTO_ORDER_FINESTRA_GG", "AUTO_ORDER_FINESTRA_LUNGA_GG", "AUTO_ORDER_MIN_VENDUTO_BREVE", "AUTO_ORDER_MIN_VENDUTO_LUNGO", "AUTO_ORDER_PESO_BREVE"],
  },
  {
    title: "Lotti di acquisto",
    description: "Quantità standard ordinate per ciascuna categoria.",
    names: ["LOTTO_SIGARETTE", "LOTTO_SIGARETTI", "LOTTO_SIGARI", "LOTTO_TRINCIATI_PER_SIGARETTA", "LOTTO_ALTRI_TABACCHI_DA_FUMO", "LOTTO_FIUTO_E_MASTICO", "LOTTO_INALAZIONE_SENZA_COMBUSTIONE", "LOTTO_ELETTRONICHE", "LOTTO_ACCESSORI"],
  },
  {
    title: "Scorte e vendite",
    description: "Soglie usate per scorte, velocità di vendita e vending.",
    names: ["SCORTA_MINIMA_NEGOZIO_VENDING", "SOGLIA_ALLERT_PCT", "FAST_VENDUTO30_MIN", "SLOW_VENDUTO30_MAX", "SLOW_TARGET_FACTOR", "FATT_SETTIMANALE", "GIORNI_STORICO_VEND", "PERIODO_VENDUTI_GG", "VENDITE_GIORNALIERE_MESE"],
  },
  {
    title: "Attività e calcoli",
    description: "Data di apertura e valori usati nei calcoli generali.",
    names: ["DATA_APERTURA", "AGGIO_PCT", "GIORNI_SETTIMANA"],
  },
];

const PARAMETER_LABELS = {
  GIORNI_COPERTURA_MIN: "Riordina sotto questa copertura",
  GIORNI_COPERTURA_TARGET: "Copertura desiderata dopo il riordino",
  AUTO_ORDER_FATTORE_SICUREZZA: "Margine di sicurezza",
  AUTO_ORDER_WEEKLY_FRIDAY: "Consegna settimanale del venerdì",
  AUTO_ORDER_LEAD_TIME_GG: "Tempo di consegna",
  AUTO_ORDER_REVIEW_PERIOD_GG: "Intervallo fra revisioni",
  AUTO_ORDER_MAX_ETA_IMPORT_GG: "Età massima dei dati importati",
  AUTO_ORDER_3_1_ENABLED: "Conferma ordini 3.1",
  AUTO_ORDER_ML_ENABLED: "Previsioni ML",
  AUTO_ORDER_FINESTRA_BREVE_GG: "Periodo di vendita recente",
  AUTO_ORDER_FINESTRA_GG: "Periodo di domanda Auto-Order",
  AUTO_ORDER_FINESTRA_LUNGA_GG: "Periodo di vendita lungo",
  AUTO_ORDER_MIN_VENDUTO_BREVE: "Vendite minime nel periodo recente",
  AUTO_ORDER_MIN_VENDUTO_LUNGO: "Vendite minime nel periodo lungo",
  AUTO_ORDER_PESO_BREVE: "Peso delle vendite recenti",
  SCORTA_MINIMA_NEGOZIO_VENDING: "Scorta da lasciare in negozio",
  SOGLIA_ALLERT_PCT: "Soglia di allerta scorte",
  FAST_VENDUTO30_MIN: "Soglia prodotti a vendita rapida",
  SLOW_VENDUTO30_MAX: "Soglia prodotti a vendita lenta",
  SLOW_TARGET_FACTOR: "Scorta per prodotti a vendita lenta",
  FATT_SETTIMANALE: "Fabbisogno settimanale",
  GIORNI_STORICO_VEND: "Periodo dello storico vendite",
  PERIODO_VENDUTI_GG: "Periodo venduti importati da Excel",
  VENDITE_GIORNALIERE_MESE: "Divisore delle vendite giornaliere",
  DATA_APERTURA: "Data di apertura attività",
  AGGIO_PCT: "Aggio tabaccaio",
  GIORNI_SETTIMANA: "Giorni per settimana",
};

const PARAMETER_HELP = {
  GIORNI_COPERTURA_MIN: "Propone un ordine quando i pezzi in negozio bastano per meno giorni di quelli indicati. Con 7 giorni, una copertura di 6 giorni fa scattare il riordino.",
  GIORNI_COPERTURA_TARGET: "Giorni di vendite che si vogliono coprire dopo il riordino. Deve essere almeno pari alla soglia che fa scattare l'ordine.",
  AUTO_ORDER_FATTORE_SICUREZZA: "Scorta aggiuntiva rispetto al fabbisogno calcolato. Con il 30%, una base di 10 pezzi diventa 13 pezzi prima dell'arrotondamento ai lotti.",
  AUTO_ORDER_WEEKLY_FRIDAY: "Usa il ciclo settimanale dei tabacchi: ordine preferito lunedì, entro mercoledì alle 11:00, consegna venerdì.",
  AUTO_ORDER_LEAD_TIME_GG: "Giorni tra ordine e consegna. A 0 resta attiva la regola precedente, basata sulla copertura desiderata.",
  AUTO_ORDER_REVIEW_PERIOD_GG: "Giorni tra due revisioni degli ordini. Se imposti un tempo di consegna, questo intervallo si somma ai giorni da coprire.",
  AUTO_ORDER_MAX_ETA_IMPORT_GG: "Blocca il riordino se i dati importati sono più vecchi di questo numero di giorni. A 0 il controllo è disattivato.",
  AUTO_ORDER_3_1_ENABLED: "Consente di confermare gli ordini con la procedura 3.1. Attivala solo dopo aver verificato lo storico e impostato tempi di consegna e revisione.",
  AUTO_ORDER_ML_ENABLED: "Abilita le previsioni basate su machine learning. Da attivare solo dopo una verifica positiva sui dati reali.",
  AUTO_ORDER_FINESTRA_BREVE_GG: "Giorni di vendite recenti considerati per cogliere i cambiamenti più rapidi.",
  AUTO_ORDER_FINESTRA_GG: "Periodo di domanda conservato per compatibilità. Il riordino automatico attuale usa i periodi breve e lungo qui sotto.",
  AUTO_ORDER_FINESTRA_LUNGA_GG: "Giorni di vendite considerati per ottenere una media più stabile, meno sensibile agli ultimi acquisti.",
  AUTO_ORDER_MIN_VENDUTO_BREVE: "Soglia di vendite del periodo recente conservata per compatibilità. Non interviene nel riordino automatico attuale.",
  AUTO_ORDER_MIN_VENDUTO_LUNGO: "Soglia di vendite del periodo lungo conservata per compatibilità. Non interviene nel riordino automatico attuale.",
  AUTO_ORDER_PESO_BREVE: "Quanto conta la domanda recente rispetto a quella del periodo lungo. Il 100% usa solo il periodo recente; il 70% usa il recente per il 70% e il lungo per il 30%.",
  SCORTA_MINIMA_NEGOZIO_VENDING: "Pezzi da lasciare sempre in negozio quando si rifornisce la vending.",
  SOGLIA_ALLERT_PCT: "Soglia percentuale di giacenza conservata per compatibilità. Il 35% equivale a 35 pezzi su una base di 100; non interviene nel riordino automatico attuale.",
  FAST_VENDUTO30_MIN: "Vendite minime negli ultimi 30 giorni per classificare un prodotto come a vendita rapida.",
  SLOW_VENDUTO30_MAX: "Vendite massime negli ultimi 30 giorni per classificare un prodotto come a vendita lenta.",
  SLOW_TARGET_FACTOR: "Parametro storico della scorta per prodotti a vendita lenta. Il 60% corrisponde a 6 pezzi su un fabbisogno base di 10; non è usato dal riordino automatico attuale.",
  FATT_SETTIMANALE: "Parametro storico del fabbisogno settimanale. Il 180% corrisponde a 18 pezzi su una base di 10; non è usato dal riordino automatico attuale.",
  GIORNI_STORICO_VEND: "Periodo dello storico vendite conservato per compatibilità. Non interviene nel riordino automatico attuale.",
  PERIODO_VENDUTI_GG: "Periodo a cui si riferisce il totale venduto importato da Excel. È un dato informativo e non entra nel riordino automatico attuale.",
  VENDITE_GIORNALIERE_MESE: "Divisore usato per stimare le vendite giornaliere nei calcoli di analisi del magazzino.",
  DATA_APERTURA: "Data di inizio attività usata come punto di partenza per gli indicatori storici.",
  AGGIO_PCT: "Quota del prezzo di vendita che resta al tabaccaio. Con il 10% su un prezzo di 10 €, il costo di acquisto stimato è 9 €.",
  GIORNI_SETTIMANA: "Numero di giorni considerati per una settimana nei calcoli storici. Non interviene nel riordino automatico attuale.",
};

const PERCENT_TYPES = {
  AUTO_ORDER_FATTORE_SICUREZZA: "extra",
  AUTO_ORDER_PESO_BREVE: "fraction",
  SOGLIA_ALLERT_PCT: "fraction",
  SLOW_TARGET_FACTOR: "fraction",
  FATT_SETTIMANALE: "fraction",
  AGGIO_PCT: "fraction",
};

const DAY_PARAMETERS = new Set(["GIORNI_COPERTURA_MIN", "GIORNI_COPERTURA_TARGET", "AUTO_ORDER_LEAD_TIME_GG", "AUTO_ORDER_REVIEW_PERIOD_GG", "AUTO_ORDER_MAX_ETA_IMPORT_GG", "AUTO_ORDER_FINESTRA_BREVE_GG", "AUTO_ORDER_FINESTRA_GG", "AUTO_ORDER_FINESTRA_LUNGA_GG", "GIORNI_STORICO_VEND", "PERIODO_VENDUTI_GG", "GIORNI_SETTIMANA"]);

function parameterHelp(row) {
  if (row.nome.startsWith("LOTTO_")) return "Numero di pezzi che compongono un lotto standard di acquisto per questa categoria.";
  return PARAMETER_HELP[row.nome] || row.descrizione;
}

function parameterUnit(name) {
  if (PERCENT_TYPES[name]) return "%";
  if (DAY_PARAMETERS.has(name)) return "gg";
  if (name.startsWith("LOTTO_") || ["SCORTA_MINIMA_NEGOZIO_VENDING", "FAST_VENDUTO30_MIN", "SLOW_VENDUTO30_MAX", "AUTO_ORDER_MIN_VENDUTO_BREVE", "AUTO_ORDER_MIN_VENDUTO_LUNGO"].includes(name)) return "pz";
  return "";
}

function displayParameterValue(row) {
  const kind = PERCENT_TYPES[row.nome];
  if (!kind) return row.valore;
  return Number(((Number(row.valore) - (kind === "extra" ? 1 : 0)) * 100).toFixed(4));
}

function storedParameterValue(name, displayed) {
  const kind = PERCENT_TYPES[name];
  if (!kind) return displayed;
  return Number(((kind === "extra" ? 1 : 0) + displayed / 100).toFixed(6));
}

function parameterLabel(row) {
  if (row.nome.startsWith("LOTTO_")) return `Lotto ${row.nome.slice(6).replaceAll("_", " ").toLowerCase()}`;
  return PARAMETER_LABELS[row.nome] || row.descrizione || row.nome.replaceAll("_", " ").toLowerCase();
}

function isValidIsoDate(year, month, day) {
  const date = new Date(Date.UTC(year, month - 1, day));
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day;
}

function openingDateToIso(value) {
  const numericValue = Number(value);
  if (!Number.isFinite(numericValue)) return "";

  const compact = String(Math.trunc(numericValue));
  if (/^\d{8}$/.test(compact)) {
    const day = Number(compact.slice(0, 2));
    const month = Number(compact.slice(2, 4));
    const year = Number(compact.slice(4));
    if (isValidIsoDate(year, month, day)) {
      return `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
    }
  }

  // Excel serial dates use 30/12/1899 as day zero.
  if (Number.isInteger(numericValue) && numericValue > 0 && numericValue < 100000) {
    return new Date(Date.UTC(1899, 11, 30) + numericValue * DAY_MS).toISOString().slice(0, 10);
  }

  return "";
}

function isoDateToCompactNumber(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return null;
  const [, year, month, day] = match;
  if (!isValidIsoDate(Number(year), Number(month), Number(day))) return null;
  return Number(`${day}${month}${year}`);
}

export default function Parametri() {
  const [rows, setRows] = useState([]);
  const [importing, setImporting] = useState(false);
  const [importReport, setImportReport] = useState(null);
  const [importProgress, setImportProgress] = useState(null);
  const [importElapsed, setImportElapsed] = useState(0);
  const [importFileName, setImportFileName] = useState("");
  const [history, setHistory] = useState([]);
  const [backups, setBackups] = useState([]);
  const [backupRetention, setBackupRetention] = useState(null);
  const [restoreTarget, setRestoreTarget] = useState(null);
  const [restoreFile, setRestoreFile] = useState(null);
  const [workingBackup, setWorkingBackup] = useState(false);
  const [openingVendingCash, setOpeningVendingCash] = useState("0");
  const [savingOpeningVendingCash, setSavingOpeningVendingCash] = useState(false);
  const [parameterSearch, setParameterSearch] = useState("");
  const [openParameterGroups, setOpenParameterGroups] = useState({ "Riordino automatico": true });
  const fileRef = useRef(null);
  const restoreFileRef = useRef(null);

  const load = async () => {
    const r = await api.get("/parametri");
    setRows(r.data);
    const openingCash = r.data.find(p => p.nome === "GIACENZA_INIZIALE_CONTANTI_VENDING");
    setOpeningVendingCash(String(openingCash?.valore ?? 0));
  };
  const loadAudit = async () => {
    const [h, b, retention] = await Promise.all([
      api.get("/import/history"),
      api.get("/backup"),
      api.get("/backup/retention-preview"),
    ]);
    setHistory(h.data || []);
    setBackups(b.data || []);
    setBackupRetention(retention.data || null);
  };
  useEffect(() => {
    load();
    loadAudit();
    window.addEventListener("backup-daily-ready", loadAudit);
    return () => window.removeEventListener("backup-daily-ready", loadAudit);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const update = async (nome, valore) => {
    try {
      await api.put(`/parametri/${nome}`, { valore: parseFloat(valore) });
      toast.success(`${nome} aggiornato`);
      load();
    } catch (err) {
      toast.error(apiErrorMessage(err, "Errore aggiornamento"));
      load();
    }
  };

  const updateOpeningVendingCash = async () => {
    const value = Number(openingVendingCash);
    if (!Number.isFinite(value) || value < 0) {
      toast.error("Inserisci una giacenza iniziale valida, uguale o superiore a zero");
      return;
    }
    setSavingOpeningVendingCash(true);
    try {
      await api.put("/parametri/GIACENZA_INIZIALE_CONTANTI_VENDING", { valore: value });
      toast.success("Giacenza iniziale vending aggiornata");
      await load();
    } catch (err) {
      toast.error(apiErrorMessage(err, "Errore aggiornamento giacenza iniziale"));
      await load();
    } finally {
      setSavingOpeningVendingCash(false);
    }
  };

  const upload = async (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    if (!window.confirm(`Import legacy controllato: il file ${f.name} può sostituire giacenze, venduti, ordini e parametri operativi. È stato verificato un backup e vuoi procedere?`)) {
      if (fileRef.current) fileRef.current.value = "";
      return;
    }
    const jobId = globalThis.crypto?.randomUUID?.() || `import-${Date.now()}`;
    const startedAt = Date.now();
    let progressTimer;
    let elapsedTimer;
    setImporting(true);
    setImportReport(null);
    setImportFileName(f.name);
    setImportElapsed(0);
    setImportProgress({ status: "running", message: "Caricamento del file Excel", percent: 2 });
    const fd = new FormData();
    fd.append("file", f);
    progressTimer = window.setInterval(async () => {
      try {
        const response = await api.get(`/import/excel-full/status/${jobId}`);
        setImportProgress(response.data);
      } catch (err) {
        if (err?.response?.status !== 404) console.warn("Stato import non disponibile", err);
      }
    }, 500);
    elapsedTimer = window.setInterval(() => {
      setImportElapsed(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
    }, 1000);
    try {
      const r = await fetch(`${API}/import/excel-full`, {
        method: "POST",
        body: fd,
        headers: { "X-Import-Job-ID": jobId, "X-Legacy-Import-Confirmed": "confermo-import-legacy" },
      });
      if (!r.ok) {
        const body = await r.json().catch(() => null);
        throw new Error(body?.detail || r.statusText || "File Excel non importabile");
      }
      const j = await r.json();
      setImportReport(j);
      setImportProgress({ status: "completed", message: "Aggiornamento completato", percent: 100 });
      const t = j.totali;
      const tot = (t.prodotti_inseriti || 0) + (t.prodotti_aggiornati || 0) + (t.listino_inseriti || 0) + (t.listino_aggiornati || 0) + (t.vending_inseriti || 0) + (t.vending_aggiornati || 0);
      toast.success(`Import completato: ${tot} righe aggiornate su ${j.fogli_trovati.length} fogli. Backup creato.`);
      load();
      loadAudit();
    } catch (err) {
      const message = err?.message || apiErrorMessage(err, "Errore import Excel");
      setImportProgress({ status: "failed", message, percent: 100 });
      toast.error(message);
    } finally {
      window.clearInterval(progressTimer);
      window.clearInterval(elapsedTimer);
      setImporting(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const downloadBackup = async (backup) => {
    const response = await api.get(`/backup/${backup.id}/download`, { responseType: "blob" });
    const disposition = response.headers?.["content-disposition"] || "";
    const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] || `gestionale-backup-${backup.id}.json`;
    const url = URL.createObjectURL(response.data);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const createBackup = async () => {
    setWorkingBackup(true);
    try {
      const response = await api.post("/backup/create", { label: "Backup manuale", reason: "manuale" });
      await downloadBackup(response.data);
      toast.success("Backup creato e scaricato");
      await loadAudit();
    } catch (err) {
      toast.error(apiErrorMessage(err, "Errore creazione backup"));
    } finally {
      setWorkingBackup(false);
    }
  };

  const pruneOldBackups = async () => {
    const count = backupRetention?.snapshot_da_svuotare || 0;
    if (!count || workingBackup) return;
    if (!window.confirm(
      `Liberare lo spazio occupato da ${count} backup interni vecchi? Verranno conservati i 3 più recenti.`
    )) return;
    setWorkingBackup(true);
    try {
      const response = await api.post("/backup/prune");
      toast.success(
        `Spazio liberato: ${formatNum(response.data.documenti_eliminati)} documenti duplicati rimossi`
      );
      await loadAudit();
    } catch (err) {
      toast.error(apiErrorMessage(err, "Pulizia backup non riuscita"));
    } finally {
      setWorkingBackup(false);
    }
  };

  const selectRestoreFile = (event) => {
    const selected = event.target.files?.[0] || null;
    setRestoreFile(selected);
  };

  const restoreBackupFile = async () => {
    if (!restoreFile) return;
    setWorkingBackup(true);
    const formData = new FormData();
    formData.append("file", restoreFile);
    try {
      const response = await api.post("/backup/restore-file", formData);
      toast.success(`Backup ripristinato: ${formatNum(response.data.restored_docs)} documenti`);
      setRestoreFile(null);
      if (restoreFileRef.current) restoreFileRef.current.value = "";
      await Promise.all([load(), loadAudit()]);
    } catch (err) {
      toast.error(apiErrorMessage(err, "Errore ripristino file di backup"));
    } finally {
      setWorkingBackup(false);
    }
  };

  const restoreBackup = async () => {
    if (!restoreTarget) return;
    setWorkingBackup(true);
    try {
      const r = await api.post(`/backup/${restoreTarget.id}/restore`);
      toast.success(`Backup ripristinato. Backup pre-ripristino: ${r.data.pre_restore_backup}`);
      setRestoreTarget(null);
      load();
      loadAudit();
    } catch (err) {
      toast.error(apiErrorMessage(err, "Errore ripristino backup"));
    } finally {
      setWorkingBackup(false);
    }
  };

  const T = importReport?.totali || {};
  const visibleParameters = rows.filter(p => p.nome !== "GIACENZA_INIZIALE_CONTANTI_VENDING");
  const groupedNames = new Set(PARAMETER_GROUPS.flatMap(group => group.names));
  const groups = [
    ...PARAMETER_GROUPS,
    { title: "Altri parametri", description: "Impostazioni tecniche meno frequenti.", names: visibleParameters.filter(p => !groupedNames.has(p.nome)).map(p => p.nome) },
  ];
  const search = parameterSearch.trim().toLocaleLowerCase("it");
  const matchingGroups = groups.map(group => ({
    ...group,
    parameters: group.names.map(name => visibleParameters.find(p => p.nome === name)).filter(Boolean).filter(p => !search || `${parameterLabel(p)} ${parameterHelp(p)} ${p.descrizione} ${p.nome}`.toLocaleLowerCase("it").includes(search)),
  })).filter(group => group.parameters.length);

  return (
    <Layout title="Parametri di sistema" subtitle="configurazione e manutenzione del gestionale">
      <Card className="mb-6 p-6">
        <div className="flex flex-col gap-5 lg:flex-row lg:items-end lg:justify-between">
          <div className="max-w-3xl">
            <div className="overline">Contabilità vending</div>
            <h2 className="mt-1 font-heading text-lg font-black text-slate-900">Giacenza contanti iniziale</h2>
            <p className="mt-1 text-sm text-slate-600">
              Indica il denaro già presente nella vending all'apertura della contabilità.
              La giacenza attuale viene calcolata come <b>giacenza iniziale + vendite in contanti − prelievi</b>.
            </p>
          </div>
          <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
            <label className="text-sm font-semibold text-slate-700">
              Importo iniziale (€)
              <input
                data-testid="opening-vending-cash-input"
                type="number"
                min="0"
                step="0.01"
                value={openingVendingCash}
                onChange={event => setOpeningVendingCash(event.target.value)}
                className="mt-1 block w-44 rounded-md border border-slate-300 px-3 py-2 text-right font-mono text-base"
              />
            </label>
            <button
              type="button"
              data-testid="opening-vending-cash-save"
              onClick={updateOpeningVendingCash}
              disabled={savingOpeningVendingCash}
              className="rounded-md bg-slate-900 px-4 py-2 text-sm font-bold text-white hover:bg-slate-800 disabled:opacity-40"
            >
              {savingOpeningVendingCash ? "Salvataggio…" : "Salva importo"}
            </button>
          </div>
        </div>
      </Card>

      <section aria-labelledby="parameter-settings-title" className="space-y-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h2 id="parameter-settings-title" className="font-heading text-xl font-black text-slate-900">Impostazioni operative</h2>
            <p className="mt-1 text-sm text-slate-600">Le modifiche vengono salvate quando esci dal campo.</p>
          </div>
          <label className="relative block w-full sm:max-w-xs">
            <MagnifyingGlass size={18} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
            <span className="sr-only">Cerca impostazione</span>
            <input type="search" value={parameterSearch} onChange={event => setParameterSearch(event.target.value)} placeholder="Cerca impostazione o codice" className="w-full rounded-md border border-slate-300 py-2 pl-10 pr-3 text-sm" />
          </label>
        </div>
        {matchingGroups.map(group => (
          <details key={group.title} open={Boolean(search || openParameterGroups[group.title])} onToggle={event => {
            const isOpen = event.currentTarget.open;
            if (!search) setOpenParameterGroups(previous => ({ ...previous, [group.title]: isOpen }));
          }} className="rounded-lg border border-slate-200 bg-white open:shadow-sm">
            <summary className="cursor-pointer px-5 py-4">
              <span className="font-heading text-base font-black text-slate-900">{group.title}</span>
              <span className="ml-2 text-xs font-semibold text-slate-500">{group.parameters.length}</span>
              <span className="mt-1 block text-sm text-slate-600">{group.description}</span>
            </summary>
            <div className="border-t border-slate-200 px-5">
              {group.parameters.map(p => (
                <div key={p.nome} data-testid={`param-row-${p.nome}`} className="flex flex-col gap-3 border-b border-slate-100 py-4 last:border-b-0 sm:flex-row sm:items-center sm:justify-between sm:gap-6">
                  <div className="min-w-0">
                    <label htmlFor={`param-${p.nome}`} className="block text-sm font-bold text-slate-900">{parameterLabel(p)}</label>
                    <p className="mt-0.5 text-xs leading-relaxed text-slate-600">{parameterHelp(p)}</p>
                    <span className="mt-1 block font-mono text-[11px] text-slate-400">{p.nome}</span>
                  </div>
                  {p.nome === "DATA_APERTURA" ? (
                    <input id={`param-${p.nome}`} data-testid={`param-input-${p.nome}`} type="date" key={`${p.nome}-${p.valore}`} defaultValue={openingDateToIso(p.valore)} className="w-full shrink-0 rounded-md border border-slate-300 px-3 py-2 text-sm sm:w-44" onBlur={event => {
                      const value = isoDateToCompactNumber(event.target.value);
                      if (value !== null && event.target.value !== openingDateToIso(p.valore)) update(p.nome, value);
                    }} />
                  ) : ["AUTO_ORDER_3_1_ENABLED", "AUTO_ORDER_WEEKLY_FRIDAY", "AUTO_ORDER_ML_ENABLED"].includes(p.nome) ? (
                    <select id={`param-${p.nome}`} data-testid={`param-input-${p.nome}`} key={`${p.nome}-${p.valore}`} defaultValue={String(p.valore)} className="w-full shrink-0 rounded-md border border-slate-300 bg-white px-3 py-2 text-sm sm:w-44" onChange={event => update(p.nome, event.target.value)}>
                      <option value="1">Attivo</option><option value="0">Disattivo</option>
                    </select>
                  ) : (
                    <div className="flex w-full shrink-0 items-center gap-2 sm:w-auto">
                      <input id={`param-${p.nome}`} aria-label={`${parameterLabel(p)}${parameterUnit(p.nome) ? ` (${parameterUnit(p.nome)})` : ""}`} data-testid={`param-input-${p.nome}`} type="number" key={`${p.nome}-${p.valore}`} step={parameterUnit(p.nome) === "%" ? "0.1" : "0.01"} min={PERCENT_TYPES[p.nome] === "extra" ? "0" : undefined} defaultValue={displayParameterValue(p)} className="min-w-0 flex-1 rounded-md border border-slate-300 px-3 py-2 text-right font-mono text-sm sm:w-32 sm:flex-none" onBlur={event => {
                        const displayed = Number(event.target.value);
                        const value = storedParameterValue(p.nome, displayed);
                        if (event.target.value.trim() && Number.isFinite(value) && value !== Number(p.valore)) update(p.nome, value);
                      }} />
                      {parameterUnit(p.nome) && <span className="w-6 shrink-0 text-xs font-bold text-slate-500" aria-hidden="true">{parameterUnit(p.nome)}</span>}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </details>
        ))}
        {!matchingGroups.length && <p className="rounded-md border border-slate-200 bg-white p-5 text-sm text-slate-600">Nessuna impostazione trovata.</p>}
      </section>

      <details className="mb-6">
        <summary className="cursor-pointer rounded-md border border-amber-200 bg-amber-50 p-4 text-sm font-bold text-amber-900">Strumenti di migrazione Excel legacy — apri solo per una procedura autorizzata</summary>
      <Card className="p-6 mt-3">
        <div className="flex items-start gap-4">
          <div className="w-12 h-12 bg-slate-900 text-white rounded-md flex items-center justify-center flex-shrink-0">
            <UploadSimple size={22} weight="bold" />
          </div>
          <div className="flex-1">
            <h2 className="font-heading font-black text-lg mb-1">Import Excel legacy controllato</h2>
            <p className="text-sm text-slate-600 mb-3">
              La WebApp e MongoDB sono la fonte operativa. Questa funzione è disabilitata per impostazione predefinita e va abilitata temporaneamente dall'amministratore solo per una migrazione verificata. Un import può sovrascrivere giacenze, venduti, ordini e parametri: controlla il backup prima di confermare.
            </p>
            <div className="flex items-center gap-3">
              <input
                ref={fileRef}
                data-testid="import-file"
                type="file"
                accept=".xlsx,.xlsm"
                onChange={upload}
                disabled={importing}
                className="text-sm block file:mr-3 file:py-2 file:px-4 file:rounded-md file:border-0 file:bg-slate-900 file:text-white file:font-medium file:cursor-pointer hover:file:bg-slate-800 disabled:opacity-40"
              />
              {importing && <span className="text-sm text-slate-500">File selezionato: {importFileName}</span>}
            </div>
            {importProgress && (
              <div
                data-testid="import-progress"
                className={`mt-4 rounded-md border p-4 ${importProgress.status === "failed" ? "border-red-200 bg-red-50" : importProgress.status === "completed" ? "border-emerald-200 bg-emerald-50" : "border-blue-200 bg-blue-50"}`}
                role="status"
                aria-live="polite"
              >
                <div className="flex items-center justify-between gap-3 text-sm">
                  <span className="flex items-center gap-2 font-bold text-slate-900">
                    {importing && <span className="h-3 w-3 animate-spin rounded-full border-2 border-blue-300 border-t-blue-700" />}
                    {importProgress.message}
                  </span>
                  <span className="font-mono text-xs text-slate-600">{importProgress.percent || 0}% · {importElapsed}s</span>
                </div>
                <div className="mt-3 h-2 overflow-hidden rounded-full bg-white/80">
                  <div
                    data-testid="import-progress-bar"
                    className={`h-full transition-all duration-300 ${importProgress.status === "failed" ? "bg-red-500" : "bg-blue-600"}`}
                    style={{ width: `${importProgress.percent || 0}%` }}
                  />
                </div>
                {importProgress.sheet && <div className="mt-2 text-xs text-slate-600">Foglio in lavorazione: <b>{importProgress.sheet}</b></div>}
              </div>
            )}
          </div>
        </div>

            {importReport && (
          <div className="mt-6 border-t border-slate-200 pt-5" data-testid="import-report">
            <div className="flex items-center gap-2 mb-3">
              <CheckCircle size={20} weight="fill" className="text-emerald-600" />
              <span className="font-heading font-black text-base">Report Import — {importReport.file}</span>
            </div>
            {importReport.backup_id && (
              <div className="mb-3 rounded-md border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-800">
                Backup automatico creato prima dell'import: <b>{importReport.backup_id}</b>
              </div>
            )}
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
              <ReportCard label="Prodotti nuovi" value={T.prodotti_inseriti} tone="ok" />
              <ReportCard label="Prodotti aggiornati" value={T.prodotti_aggiornati} tone="info" />
              <ReportCard label="Listino ADM nuovi" value={T.listino_inseriti} tone="ok" />
              <ReportCard label="Listino ADM aggiornati" value={T.listino_aggiornati} tone="info" />
              <ReportCard label="Vending nuove col." value={T.vending_inseriti} tone="ok" />
              <ReportCard label="Vending aggiornate" value={T.vending_aggiornati} tone="info" />
              <ReportCard label="Righe Smart Venue" value={T.smart_venue_righe} tone="info" />
              <ReportCard label="Storico ordini" value={T.storico_ricreato} tone="info" />
              <ReportCard label="Vendite storiche" value={T.db_storico_vend_righe} tone="info" />
              <ReportCard label="Parametri aggiornati" value={T.parametri_aggiornati} tone="info" />
            </div>

            {T.parametri_saltati > 0 && (
              <div className="text-xs bg-amber-50 border border-amber-200 rounded-md p-3 mb-3 flex items-start gap-2">
                <WarningCircle size={16} className="text-amber-700 flex-shrink-0 mt-0.5" />
                <div>
                  <b>{T.parametri_saltati}</b> parametro/i nel foglio Excel <b>non</b> sono stati importati perché non presenti nel DB.
                  Se vuoi aggiungerli, usa l'inserimento manuale qui sotto.
                </div>
              </div>
            )}

            <details className="text-xs text-slate-600">
              <summary className="cursor-pointer font-bold uppercase tracking-wider text-slate-500">Dettaglio per foglio</summary>
              <div className="mt-2 space-y-1 font-mono">
                {importReport.fogli_trovati.map(f => (
                  <div key={f} className="flex gap-2"><Badge tone="ok">{f}</Badge>
                    <span>{JSON.stringify(importReport.dettaglio[f])}</span>
                  </div>
                ))}
                {importReport.fogli_mancanti.map(f => (
                  <div key={f} className="flex gap-2"><Badge tone="warning">{f}</Badge><span className="text-slate-500">non presente nell'Excel</span></div>
                ))}
              </div>
            </details>
          </div>
        )}
      </Card>
      </details>

      <details className="mb-6 rounded-lg border border-slate-200 bg-white">
        <summary className="cursor-pointer px-5 py-4 font-heading text-base font-black text-slate-900">Backup, ripristino e storico import</summary>
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6 p-4 pt-0">
        <Card className="p-5">
          <div className="flex items-start justify-between gap-3 mb-4">
            <div>
              <h2 className="font-heading font-black text-lg">Backup e ripristino</h2>
              <p className="text-sm text-slate-600">Il primo utilizzo della giornata crea automaticamente un backup completo. Puoi anche scaricarne una copia sul Mac.</p>
            </div>
            <button data-testid="backup-create-download" onClick={createBackup} disabled={workingBackup} className="flex items-center gap-2 rounded-md bg-slate-900 px-4 py-2 text-sm font-bold text-white hover:bg-slate-800 disabled:opacity-40">
              <DownloadSimple size={16} /> Backup e scarica
            </button>
          </div>
          <div className="mb-4 rounded-md border border-blue-100 bg-blue-50 p-3">
            <div className="text-xs font-bold uppercase tracking-wider text-blue-900">Ripristina da file</div>
            <p className="mt-1 text-xs text-blue-800">Seleziona un file <code>gestionale-backup-….json</code>. Prima del ripristino verrà salvata automaticamente una copia dello stato attuale.</p>
            <input
              ref={restoreFileRef}
              data-testid="backup-restore-file"
              type="file"
              accept=".json,application/json"
              onChange={selectRestoreFile}
              disabled={workingBackup}
              className="mt-3 block w-full text-sm file:mr-3 file:rounded-md file:border-0 file:bg-white file:px-3 file:py-2 file:font-semibold file:text-blue-900"
            />
          </div>
          <div className="mb-4 rounded-md border border-amber-200 bg-amber-50 p-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="text-xs font-bold uppercase tracking-wider text-amber-900">Spazio MongoDB</div>
                <p className="mt-1 text-xs text-amber-800">
                  Il gestionale conserva 3 backup completi e 6 checkpoint settoriali recenti. I file scaricati sul Mac non vengono toccati.
                </p>
                {backupRetention?.snapshot_da_svuotare > 0 ? (
                  <p className="mt-1 text-xs font-semibold text-amber-900">
                    {formatNum(backupRetention.snapshot_da_svuotare)} backup vecchi · circa {formatNum(backupRetention.documenti_da_eliminare_stimati)} documenti duplicati da rimuovere
                  </p>
                ) : null}
              </div>
              <button
                type="button"
                data-testid="backup-prune"
                onClick={pruneOldBackups}
                disabled={workingBackup || !backupRetention?.snapshot_da_svuotare}
                className="rounded-md border border-amber-300 bg-white px-3 py-2 text-xs font-bold text-amber-900 hover:bg-amber-100 disabled:opacity-40"
              >
                Libera spazio
              </button>
            </div>
          </div>
          <div className="space-y-2">
            {backups.slice(0, 6).map(b => (
              <div key={b.id} className="flex items-center justify-between gap-3 rounded-md border border-slate-200 px-3 py-2 text-sm">
                <div className="min-w-0">
                  <div className="flex min-w-0 items-center gap-2">
                    <div className="font-semibold truncate">{b.label}</div>
                    <Badge tone={b.partial ? "neutral" : "ok"}>{b.partial ? "Settoriale" : "Completo"}</Badge>
                  </div>
                  <div className="text-xs text-slate-500">{new Date(b.created_at).toLocaleString("it-IT")} · {formatNum(b.total_docs)} documenti · {b.reason}</div>
                </div>
                <div className="flex shrink-0 gap-2">
                  {!b.partial && <button onClick={() => downloadBackup(b).catch(err => toast.error(apiErrorMessage(err, "Download backup non riuscito")))} className="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-50">Scarica</button>}
                  <button onClick={() => setRestoreTarget(b)} className="rounded-md border border-red-200 px-3 py-1.5 text-xs font-bold text-red-700 hover:bg-red-50">Ripristina</button>
                </div>
              </div>
            ))}
            {!backups.length && <div className="text-sm text-slate-400">Nessun backup registrato.</div>}
          </div>
        </Card>

        <Card className="p-5">
          <h2 className="font-heading font-black text-lg mb-4">Storico import</h2>
          <div className="space-y-2">
            {history.slice(0, 8).map(h => (
              <div key={h.id} className="rounded-md border border-slate-200 px-3 py-2 text-sm">
                <div className="flex justify-between gap-3">
                  <span className="font-semibold truncate">{h.file}</span>
                  <span className="text-xs text-slate-500">{new Date(h.created_at).toLocaleString("it-IT")}</span>
                </div>
                <div className="mt-1 text-xs text-slate-600">
                  Prodotti {formatNum((h.totali?.prodotti_inseriti || 0) + (h.totali?.prodotti_aggiornati || 0))} · Vendite storiche {formatNum(h.totali?.db_storico_vend_righe)} · Errori {formatNum(h.errori)}
                </div>
              </div>
            ))}
            {!history.length && <div className="text-sm text-slate-400">Nessun import registrato.</div>}
          </div>
        </Card>
      </div>
      </details>


      <ConfirmDialog
        open={Boolean(restoreTarget)}
        title="Ripristinare questo backup?"
        confirmLabel="Ripristina backup"
        danger
        loading={workingBackup}
        onCancel={() => setRestoreTarget(null)}
        onConfirm={restoreBackup}
      >
        <p>Il database operativo verrà riportato allo stato del backup <b>{restoreTarget?.label}</b>.</p>
        <p className="mt-2 text-slate-600">Prima del ripristino verrà creato automaticamente un nuovo backup dello stato attuale.</p>
      </ConfirmDialog>
      <ConfirmDialog
        open={Boolean(restoreFile)}
        title="Ripristinare il backup dal file?"
        confirmLabel="Ripristina dal file"
        danger
        loading={workingBackup}
        onCancel={() => {
          setRestoreFile(null);
          if (restoreFileRef.current) restoreFileRef.current.value = "";
        }}
        onConfirm={restoreBackupFile}
      >
        <p>Verrà caricato <b>{restoreFile?.name}</b> e i dati operativi attuali saranno sostituiti.</p>
        <p className="mt-2 text-slate-600">Il file viene controllato integralmente prima di modificare il database.</p>
      </ConfirmDialog>
    </Layout>
  );
}

function ReportCard({ label, value, tone }) {
  const toneColor = { ok: "text-emerald-700 bg-emerald-50 border-emerald-200", info: "text-slate-900 bg-white border-slate-200" }[tone] || "";
  return (
    <div className={`border rounded-md p-3 ${toneColor}`}>
      <div className="overline">{label}</div>
      <div className="font-heading font-black text-2xl mt-1 tabular-nums">{formatNum(value || 0)}</div>
    </div>
  );
}
