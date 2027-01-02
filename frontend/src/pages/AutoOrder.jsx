import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import Layout from "../components/Layout";
import { api, API, apiErrorMessage } from "../lib/api";
import { Card, KpiCard, Badge, formatEur, formatNum } from "../components/UI";
import { useSortSearch, Th, SearchBar } from "../lib/tableHooks";
import { toast } from "sonner";
import ConfirmDialog from "../components/ConfirmDialog";
import { ChevronDown, Plus, Trash2 } from "lucide-react";
import { shortCategory } from "../lib/categories";
import { reviewOrder } from "../lib/orderReview";
import "./AutoOrder.css";

const receiptDateLabel = value => {
  const day = String(value || "").slice(0, 10);
  return /^\d{4}-\d{2}-\d{2}$/.test(day) ? day.split("-").reverse().join("/") : "data non disponibile";
};
const proposedDelivery = forecast => forecast?.delivery_schedule?.delivery_date
  || forecast?.rows?.find(row => row.supplier_delivery_date)?.supplier_delivery_date || "";
const forecastNumber = value => {
  const amount = Number(value) || 0;
  if (amount > 0 && amount < 0.5) return "meno di 1";
  return new Intl.NumberFormat("it-IT", { maximumFractionDigits: 0 }).format(Math.round(amount));
};
const forecastPieces = value => {
  const amount = Number(value) || 0;
  if (amount > 0 && amount < 0.5) return "meno di un pezzo";
  const pieces = Math.round(amount);
  return `circa ${forecastNumber(amount)} ${pieces === 1 ? "pezzo" : "pezzi"}`;
};
const forecastQuality = value => {
  const code = typeof value === "string" ? value : value?.quality;
  return ({
    OBSERVED: "scorte passate note",
    AVAILABILITY_UNVERIFIED: "alcune scorte passate non sono note",
    SPARSE: "poche vendite: stima meno sicura",
  })[code] || "non disponibile";
};
const dataQuality = value => ({
  DATI_AFFIDABILI: "dati aggiornati",
  DATI_PARZIALI: "mancano alcuni dati",
  DATI_INCOERENTI: "alcuni dati non tornano",
})[value] || "dati da controllare";

export default function AutoOrder() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [comparison, setComparison] = useState(null);
  const [comparisonError, setComparisonError] = useState("");
  const [pilotCaptureError, setPilotCaptureError] = useState("");
  const [orderPolicy, setOrderPolicy] = useState("AUTO_ORDER_2");
  const orderPolicyRef = useRef(null);
  const [excludedCategories, setExcludedCategories] = useState([]);
  const [mostraEsclusi, setMostraEsclusi] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmedKeys, setConfirmedKeys] = useState(() => new Set());
  const [savedBatchKey, setSavedBatchKey] = useState("");
  const [savedConfirmationKey, setSavedConfirmationKey] = useState("");
  const [pendingOrders, setPendingOrders] = useState([]);
  const [suppliesError, setSuppliesError] = useState("");
  const [receiptCandidates, setReceiptCandidates] = useState({});
  const [deliveryDrafts, setDeliveryDrafts] = useState({});
  const [supplierChanged, setSupplierChanged] = useState(false);
  const [supplierName, setSupplierName] = useState("");
  const [expectedDelivery, setExpectedDelivery] = useState("");
  const [draftRows, setDraftRows] = useState([]);
  const [selectedToAdd, setSelectedToAdd] = useState("");
  const [productSearch, setProductSearch] = useState("");
  const [manualQuantity, setManualQuantity] = useState("");
  const [planningOpen, setPlanningOpen] = useState(false);
  const [expandedCode, setExpandedCode] = useState("");
  const [coverageDays, setCoverageDays] = useState("14");
  const [coverageSaving, setCoverageSaving] = useState(false);
  const [needDays, setNeedDays] = useState("7");
  const [needResult, setNeedResult] = useState(null);
  const [needLoading, setNeedLoading] = useState(false);
  const [needError, setNeedError] = useState("");
  const [needQuery, setNeedQuery] = useState("");
  const [needExpandedCode, setNeedExpandedCode] = useState("");
  const scrollPositionRef = useRef(null);
  const [acknowledgePartial, setAcknowledgePartial] = useState(false);
  const [partialReason, setPartialReason] = useState("");
  const [acknowledgeExcess, setAcknowledgeExcess] = useState(false);
  const [acknowledgeReview, setAcknowledgeReview] = useState(false);
  const draftRowsRef = useRef([]);
  const originalDraftRef = useRef("[]");
  const allRighe = draftRows.filter(row => !excludedCategories.includes(row.categoria));
  const allEsclusi = data?.esclusi || [];
  const sourceRows = [...(data?.righe || []), ...allEsclusi];
  const categorieDisponibili = Array.from(new Set([...draftRows, ...allEsclusi].map(r => r.categoria).filter(Boolean))).sort();
  const ordiniCategoria = allRighe;
  const draftCodes = new Set(draftRows.map(r => r.codice));
  const esclusiDisponibili = allEsclusi.filter(r => !draftCodes.has(r.codice));
  const esclusiCategoria = esclusiDisponibili.filter(row => !excludedCategories.includes(row.categoria));
  const righeCategoria = mostraEsclusi ? [...ordiniCategoria, ...esclusiCategoria] : ordiniCategoria;
  const totaleCategoria = ordiniCategoria.reduce((totale, r) => totale + (r.totale || 0), 0);
  const missingCosts = ordiniCategoria.filter(row => row.costo_unitario_acquisto == null).length;
  const knownCost = ordiniCategoria.reduce((sum, row) => sum + (row.costo_unitario_acquisto == null ? 0 : Number(row.costo_unitario_acquisto) * Number(row.qta_da_ordinare || 0)), 0);
  const scheduleReady = Number(data?.parametri?.AUTO_ORDER_WEEKLY_FRIDAY) === 1 ||
    (Number(data?.parametri?.AUTO_ORDER_LEAD_TIME_GG) > 0 && Number(data?.parametri?.AUTO_ORDER_REVIEW_PERIOD_GG) > 0);
  const reviewAlerts = reviewOrder(comparison, allRighe, data?.data_quality, scheduleReady);
  const coperturaMin = data?.parametri?.GIORNI_COPERTURA_MIN || 7;
  const breveGg = data?.finestra_breve_gg || 10;
  const lungoGg = data?.finestra_lunga_gg || 30;
  const snapshotKey = data?.snapshot_key || "";
  const draftSignature = JSON.stringify(allRighe.map(r => [r.codice, r.qta_da_ordinare, Boolean(r.aggiunto_manualmente)]).sort((a, b) => a[0].localeCompare(b[0])));
  const confirmationKey = `${orderPolicy}:${snapshotKey}:${orderPolicy === "AUTO_ORDER_3_1" ? comparison?.policy_snapshot_key || "" : ""}:${draftSignature}`;
  const alreadyConfirmed = Boolean(snapshotKey && confirmedKeys.has(confirmationKey));
  const invalidRows = allRighe.filter(row => {
    const quantity = Number(row.qta_da_ordinare);
    const lot = Math.max(1, Number(row.lotto_ordine) || 1);
    return !Number.isInteger(quantity) || quantity <= 0 || quantity % lot !== 0 ||
      (orderPolicy !== "AUTO_ORDER_3_1" && Number(row.quantita_in_arrivo || 0) > 0 && quantity > Number(row.quantita_integrativa_massima || 0));
  });
  const excessRows = orderPolicy === "AUTO_ORDER_3_1" ? allRighe.filter(row =>
    !row.aggiunto_manualmente && Number.isInteger(Number(row.qta_da_ordinare)) &&
    Number(row.qta_da_ordinare) > Number(row.quantita_3_1_massima || 0)) : [];
  const savedCurrentBatch = Boolean(savedBatchKey && savedConfirmationKey === confirmationKey);
  const pendingPieces = [...(data?.righe || []), ...(data?.esclusi || [])].reduce((sum, row) => sum + (Number(row.quantita_in_arrivo) || 0) + (Number(row.quantita_senza_data) || 0), 0);
  const dataRiferimento = data?.data_riferimento_domanda
    ? new Date(`${data.data_riferimento_domanda}T00:00:00`).toLocaleDateString("it-IT")
    : null;
  const needRows = (needResult?.rows || []).filter(row =>
    `${row.codice || ""} ${row.descrizione || ""}`.toLocaleLowerCase("it").includes(needQuery.trim().toLocaleLowerCase("it")));
  const { rows: righe, sortKey, sortDir, toggle, setSort, query, setQuery } = useSortSearch(righeCategoria, {
    initial: "totale", dir: "desc",
    searchFields: ["codice", "descrizione", "categoria", "stato", "motivo"],
  });

  const make31Draft = (nativeData, forecast) => {
    const original = new Map([...(nativeData.righe || []), ...(nativeData.esclusi || [])].map(row => [row.codice, row]));
    return (forecast?.rows || [])
      .filter(row => Number(row.quantita_suggerita) > 0 && row.qualita_previsione === "OSSERVABILE" && !(row.anomalie || []).length)
      .map(row => {
        const source = original.get(row.codice);
        if (!source || source.anomalia || (source.anomalie_riconciliazione || []).length || (source.anomalie_forniture || []).length || Number(source.quantita_senza_data || 0) > 0) return null;
        const quantity = Number(row.quantita_suggerita);
        return {
          ...source, stato: "ORDINA ORA", qta_da_ordinare: quantity,
          totale: Math.round(Number(source.prezzo || 0) * quantity * 100) / 100,
          quantita_3_1_massima: quantity, motivo: row.motivazione,
        };
      }).filter(Boolean);
  };

  const applyPolicy = (policy, forecast = comparison) => {
    if (!data) return;
    if (policy === "AUTO_ORDER_3_1" && !forecast?.operational_ready) {
      toast.error("3.1 non attivabile: controlla parametri, storico e qualità dei dati");
      return;
    }
    if (JSON.stringify(draftRows.map(row => [row.codice, row.qta_da_ordinare])) !== originalDraftRef.current &&
        !window.confirm("La bozza corrente ha modifiche non salvate. Sostituirla con le proposte della politica selezionata?")) return;
    const nextRows = policy === "AUTO_ORDER_3_1" ? make31Draft(data, forecast) : (data.righe || []);
    orderPolicyRef.current = policy;
    setOrderPolicy(policy);
    setExpectedDelivery(policy === "AUTO_ORDER_3_1"
      ? proposedDelivery(forecast) : "");
    draftRowsRef.current = nextRows;
    originalDraftRef.current = JSON.stringify(nextRows.map(row => [row.codice, row.qta_da_ordinare]));
    setDraftRows(nextRows);
    setSavedBatchKey("");
    setSavedConfirmationKey("");
  };

  const load = useCallback(async (refresh = false, notifyError = true) => {
    if (refresh && JSON.stringify(draftRowsRef.current.map(row => [row.codice, row.qta_da_ordinare])) !== originalDraftRef.current) {
      if (!window.confirm("La bozza contiene modifiche non salvate. Ricalcolare e sostituire la bozza?")) return false;
    }
    setLoading(true);
    setError("");
    setComparisonError("");
    setSuppliesError("");
    try {
      const r = await api.get("/auto-order", { timeout: 20000 });
      setData(r.data);
      setCoverageDays(String(r.data?.parametri?.GIORNI_COPERTURA_TARGET || 14));
      const comparisonRequest = api.get("/auto-order/confronto", { timeout: 90000 })
        .then(response => {
          if (response.data?.mode === "CONFRONTO_SENZA_CONFERMA") return response.data;
          setComparisonError("Risposta 3.1 non valida. Riprova il calcolo.");
          return null;
        })
        .catch(err => {
          setComparisonError(`Previsione 3.1 non disponibile: ${apiErrorMessage(err, "errore del server")}. Riprova con Ricalcola.`);
          return null;
        });
      try {
        const supplies = await api.get("/auto-order/forniture", { timeout: 20000 });
        setPendingOrders(Array.isArray(supplies.data) ? supplies.data : []);
      } catch (supplyError) {
        setPendingOrders([]);
        setSuppliesError(apiErrorMessage(supplyError, "Forniture pendenti non disponibili. Riprova il caricamento prima di gestire le forniture."));
      }
      const forecast = await comparisonRequest;
      setComparison(forecast);
      const preferred = orderPolicyRef.current || "AUTO_ORDER_2";
      const selected = preferred === "AUTO_ORDER_3_1" && forecast?.operational_ready
        ? "AUTO_ORDER_3_1" : "AUTO_ORDER_2";
      orderPolicyRef.current = selected;
      setOrderPolicy(selected);
      setExpectedDelivery(selected === "AUTO_ORDER_3_1"
        ? proposedDelivery(forecast) : "");
      const nextRows = selected === "AUTO_ORDER_3_1" ? make31Draft(r.data, forecast) : (r.data.righe || []);
      if (process.env.REACT_APP_AUTO_ORDER_PERFORMANCE_ENABLED === "1") {
        try {
          const key = `auto-order-pilot-first:${r.data.snapshot_key}:${selected}`;
          if (!window.sessionStorage.getItem(key)) {
            const ready = Number(r.data?.parametri?.AUTO_ORDER_WEEKLY_FRIDAY) === 1 ||
              (Number(r.data?.parametri?.AUTO_ORDER_LEAD_TIME_GG) > 0 && Number(r.data?.parametri?.AUTO_ORDER_REVIEW_PERIOD_GG) > 0);
            window.sessionStorage.setItem(key, JSON.stringify({
              kind: "auto_order_first_draft_v1", captured_at: new Date().toISOString(),
              server_created_at: r.data.created_at, snapshot_key: r.data.snapshot_key,
              policy_snapshot_key: forecast?.policy_snapshot_key || null,
              selected_policy: selected, comparison_available: Boolean(forecast),
              rows: nextRows.map(row => ({ code: row.codice, quantity: row.qta_da_ordinare,
                lot: row.lotto_ordine, status: row.stato })),
              alerts: reviewOrder(forecast, nextRows, r.data.data_quality, ready),
            }));
          }
          window.sessionStorage.setItem("auto-order-pilot-latest-key", key);
          setPilotCaptureError("");
        } catch (_captureError) {
          setPilotCaptureError("Prima bozza del pilota non salvata nel browser: registra manualmente prima di modificare.");
        }
      }
      draftRowsRef.current = nextRows;
      originalDraftRef.current = JSON.stringify(nextRows.map(row => [row.codice, row.qta_da_ordinare]));
      setDraftRows(nextRows);
      setSavedBatchKey("");
      setSavedConfirmationKey("");
      setSupplierChanged(false);
      setNeedResult(null);
      return true;
    } catch (err) {
      const timedOut = err.code === "ECONNABORTED";
      const message = timedOut
        ? "Il calcolo sta richiedendo troppo tempo. Riprova tra qualche secondo."
        : apiErrorMessage(err, "Impossibile calcolare gli ordini. Controlla la connessione e riprova.");
      setError(message);
      if (notifyError) toast.error(message);
      return false;
    } finally {
      setLoading(false);
    }
  }, []);
  const simulateNeed = async () => {
    const days = Number(needDays);
    if (![7, 14, 30].includes(days)) return;
    setNeedLoading(true);
    setNeedError("");
    setNeedResult(null);
    setNeedExpandedCode("");
    try {
      const response = await api.get(`/auto-order/fabbisogno?giorni=${days}`, { timeout: 90000 });
      if (response.data?.mode !== "SIMULAZIONE_SOLA_LETTURA" ||
          Number(response.data?.giorni) !== days || !Array.isArray(response.data?.rows)) {
        throw new Error("Risposta della simulazione non valida");
      }
      setNeedResult(response.data);
    } catch (err) {
      setNeedError(apiErrorMessage(err, "Simulazione non disponibile. Riprova il calcolo."));
    } finally {
      setNeedLoading(false);
    }
  };
  useEffect(() => { load(); }, [load]);
  useLayoutEffect(() => {
    if (scrollPositionRef.current === null) return;
    if (window.scrollY !== scrollPositionRef.current) window.scrollTo(0, scrollPositionRef.current);
    scrollPositionRef.current = null;
  }, [draftRows]);

  const saveCoverage = async () => {
    const days = Number(coverageDays);
    if (!Number.isInteger(days) || days < 1 || days > 364) {
      toast.error("Indica un numero intero di giorni tra 1 e 364.");
      return;
    }
    if (JSON.stringify(draftRowsRef.current.map(row => [row.codice, row.qta_da_ordinare])) !== originalDraftRef.current &&
        !window.confirm("La bozza ha modifiche non salvate. Ricalcolarla con il nuovo periodo?")) return;
    setCoverageSaving(true);
    try {
      await api.put("/parametri/GIORNI_COPERTURA_TARGET", { valore: days });
      const recalculated = await load(false, false);
      if (recalculated) toast.success("Periodo di copertura aggiornato. Proposte ricalcolate.");
      else toast.error("Periodo di copertura salvato, ma il ricalcolo non è riuscito. Riprova.");
    } catch (err) {
      toast.error(apiErrorMessage(err, "Impossibile salvare il periodo di copertura."));
    } finally {
      setCoverageSaving(false);
    }
  };
  const conferma = async () => {
    setConfirming(true);
    try {
      const r = await api.post("/auto-order/conferma", {
        snapshot_key: snapshotKey,
        policy_version: orderPolicy,
        policy_snapshot_key: orderPolicy === "AUTO_ORDER_3_1" ? comparison?.policy_snapshot_key : null,
        fornitore: supplierName.trim() || null,
        data_consegna_prevista: expectedDelivery || null,
        righe: allRighe.map(row => ({ codice: row.codice, quantita: row.qta_da_ordinare, ...(row.aggiunto_manualmente ? { aggiunto_manualmente: true } : {}) })),
        conferma_dati_parziali: acknowledgePartial,
        motivo_deroga: acknowledgePartial ? partialReason.trim() : null,
        conferma_quantita_superiori: excessRows.length > 0 && acknowledgeExcess,
      });
      if (snapshotKey) setConfirmedKeys(keys => new Set(keys).add(confirmationKey));
      setSavedBatchKey(r.data.batch_key || "");
      setSavedConfirmationKey(confirmationKey);
      setNeedResult(null);
      toast.success(`${r.data.ordinati} righe ordine fornitore ${r.data.duplicate ? "gia presenti" : "create"}`);
      setConfirmOpen(false);
    } catch (err) {
      toast.error(apiErrorMessage(err, "Errore durante la conferma Auto-Order"));
    } finally {
      setConfirming(false);
    }
  };

  const updateSupply = async (batch, state = null) => {
    try {
      const payload = { version: batch.version || 0 };
      if (state) payload.stato = state;
      const draft = deliveryDrafts[batch.batch_key];
      const delivery = draft?.version === payload.version ? draft.date : batch.data_consegna_prevista;
      if (delivery && !state) payload.data_consegna_prevista = delivery;
      const response = await api.patch(`/auto-order/forniture/${encodeURIComponent(batch.batch_key)}`, payload);
      setPendingOrders(rows => state === "ANNULLATO" ? rows.filter(row => row.batch_key !== batch.batch_key) : rows.map(row => row.batch_key === batch.batch_key ? { ...response.data, righe: row.righe } : row));
      setDeliveryDrafts(current => { const next = { ...current }; delete next[batch.batch_key]; return next; });
      setSupplierChanged(true);
      setNeedResult(null);
      toast.success("Fornitura aggiornata. Ricalcola Auto-Order prima di confermare.");
    } catch (err) {
      toast.error(apiErrorMessage(err, "Impossibile aggiornare la fornitura"));
    }
  };

  const findExistingReceipts = async batch => {
    try {
      const response = await api.get(`/auto-order/forniture/${encodeURIComponent(batch.batch_key)}/carichi-esistenti`);
      setReceiptCandidates(current => ({ ...current, [batch.batch_key]: response.data.carichi || [] }));
    } catch (err) {
      toast.error(apiErrorMessage(err, "Impossibile verificare i carichi già registrati"));
    }
  };

  const closeWithExistingReceipt = async (batch, receipt) => {
    const missing = Object.entries(receipt.mancanti || {}).map(([code, qty]) => `${code}: ${qty}`).join(", ") || "nessuno";
    const extra = Object.entries(receipt.extra || {}).map(([code, qty]) => `${code}: ${qty}`).join(", ") || "nessuno";
    if (!window.confirm(`Ordine ${batch.batch_key} (${(batch.righe || []).reduce((sum, row) => sum + Number(row.quantita_ordinata ?? row.quantita ?? 0), 0)} pezzi)\nCarico ${receipt.file_sorgente || receipt.ricezione_id} del ${receiptDateLabel(receipt.data)} (${receipt.pezzi_caricati} pezzi)\nMancanti: ${missing}\nExtra: ${extra}\nConfermi che sono lo stesso ordine? Il magazzino non sarà caricato nuovamente.`)) return;
    try {
      await api.post(`/auto-order/forniture/${encodeURIComponent(batch.batch_key)}/chiudi-con-carico/${encodeURIComponent(receipt.ricezione_id)}`, {
        version: batch.version || 0,
        conferma_differenze: true,
      });
      setPendingOrders(rows => rows.filter(row => row.batch_key !== batch.batch_key));
      setSupplierChanged(true);
      setNeedResult(null);
      toast.success("Carico esistente collegato; ordine chiuso senza nuovo carico merce. Ricalcola Auto-Order.");
    } catch (err) {
      toast.error(apiErrorMessage(err, "Impossibile riconciliare il carico"));
    }
  };

  const downloadOrder = (format) => {
    const label = format === "excel" ? "Excel" : "PDF";
    const enteredSupplier = window.prompt(`Nome fornitore per il file ${label}:`, "Fornitore");
    if (enteredSupplier === null) return;
    const fornitore = enteredSupplier.trim() || "Fornitore";
    const params = new URLSearchParams({ fornitore });
    if (savedBatchKey && savedConfirmationKey === confirmationKey) {
      params.set("batch_key", savedBatchKey);
    } else {
      if (orderPolicy === "AUTO_ORDER_3_1") {
        params.set("policy_version", orderPolicy);
        params.set("policy_snapshot_key", comparison?.policy_snapshot_key || "");
      }
      params.set("snapshot_key", snapshotKey);
      params.set("selezione", JSON.stringify(allRighe.map(row => ({ codice: row.codice, quantita: row.qta_da_ordinare, ...(row.aggiunto_manualmente ? { aggiunto_manualmente: true } : {}) }))));
    }
    const url = `${API}/auto-order/${format}?${params.toString()}`;
    window.open(url, "_blank");
  };

  const changeQuantity = (codice, value) => {
    scrollPositionRef.current = window.scrollY;
    const quantity = value === "" ? "" : Number(value);
    setDraftRows(rows => {
      const next = rows.map(row => row.codice === codice
        ? { ...row, qta_da_ordinare: quantity, totale: Number.isFinite(quantity) ? Math.round(quantity * (row.prezzo || 0) * 100) / 100 : 0 }
        : row);
      draftRowsRef.current = next;
      return next;
    });
  };

  const removeRow = (codice) => {
    setDraftRows(rows => { const next = rows.filter(row => row.codice !== codice); draftRowsRef.current = next; return next; });
  };

  const canManuallyAdd = row => Boolean(row && !row.anomalia && !(row.anomalie_riconciliazione || []).length
    && !(row.anomalie_forniture || []).length
    && (!Number(row.quantita_in_arrivo || 0) || (orderPolicy !== "AUTO_ORDER_3_1" && row.stato === "ORDINA ORA" && Number(row.quantita_integrativa_massima || 0) > 0))
    && !Number(row.quantita_senza_data || 0)
    && row.stato !== "ORDINE IN ARRIVO" && !excludedCategories.includes(row.categoria)
    && !draftCodes.has(row.codice)
    && (orderPolicy !== "AUTO_ORDER_3_1" || (comparison?.operational_ready &&
      !comparison.rows.some(candidate => candidate.codice === row.codice && (candidate.anomalie || []).length))));

  const addRow = (codice = selectedToAdd, requestedQuantity = manualQuantity) => {
    const row = sourceRows.find(item => item.codice === codice);
    if (!canManuallyAdd(row)) return;
    const quantity = Number(requestedQuantity);
    const lotto = Math.max(1, Number(row.lotto_ordine) || 1);
    if (!Number.isInteger(quantity) || quantity <= 0 || quantity % lotto !== 0) {
      toast.error(`Per ${row.descrizione} inserisci una quantità positiva multipla del lotto ${lotto}`);
      return;
    }
    const forecastMax = comparison?.rows?.find(item => item.codice === codice)?.quantita_suggerita;
    if (orderPolicy !== "AUTO_ORDER_3_1" && Number(row.quantita_in_arrivo || 0) > 0 && quantity > Number(row.quantita_integrativa_massima || 0)) {
      toast.error(`La quantità integrativa massima per ${row.descrizione} è ${row.quantita_integrativa_massima}`);
      return;
    }
    setDraftRows(rows => { const next = [...rows, {
      ...row,
      stato: "ORDINA ORA",
      motivo: `AGGIUNTO MANUALMENTE · ${row.motivo}`,
      qta_da_ordinare: quantity,
      aggiunto_manualmente: orderPolicy === "AUTO_ORDER_3_1",
      quantita_3_1_massima: orderPolicy === "AUTO_ORDER_3_1" ? Number(forecastMax || 0) : undefined,
      totale: Math.round(quantity * (row.prezzo || 0) * 100) / 100,
    }]; draftRowsRef.current = next; return next; });
    setSelectedToAdd("");
    setProductSearch("");
    setManualQuantity("");
  };

  const productSearchResults = (() => {
    const search = productSearch.trim().toLocaleLowerCase("it");
    if (!search || selectedToAdd) return [];
    return [...new Map([...sourceRows, ...draftRows].map(row => [row.codice, row])).values()]
      .filter(row => [row.codice, row.descrizione, row.categoria]
        .some(value => String(value || "").toLocaleLowerCase("it").includes(search)))
      .sort((a, b) => {
        const aCode = String(a.codice || "").toLocaleLowerCase("it");
        const bCode = String(b.codice || "").toLocaleLowerCase("it");
        return Number(bCode === search) - Number(aCode === search)
          || Number(bCode.startsWith(search)) - Number(aCode.startsWith(search))
          || String(a.descrizione || "").localeCompare(String(b.descrizione || ""), "it");
      })
      .slice(0, 12);
  })();

  const selectProduct = row => {
    if (!canManuallyAdd(row)) return;
    setSelectedToAdd(row.codice);
    setProductSearch(`${row.codice} · ${row.descrizione}`);
    setManualQuantity(String(Math.max(1, Number(row.lotto_ordine) || 1)));
  };

  const handleProductSearchKeyDown = event => {
    if (event.key === "Escape") {
      setProductSearch("");
      setSelectedToAdd("");
      setManualQuantity("");
      return;
    }
    if (event.key !== "Enter") return;
    event.preventDefault();
    if (selectedToAdd) addRow(selectedToAdd, manualQuantity);
    else if (productSearchResults.find(canManuallyAdd)) selectProduct(productSearchResults.find(canManuallyAdd));
  };

  return (
    <Layout title="Auto-Order" subtitle="fabbisogno reale basato sulle vendite recenti">
      <details className="mb-5 rounded-md border border-slate-200 bg-white p-4 text-sm">
        <summary className="cursor-pointer font-semibold text-slate-700">Come funziona l’ordine</summary>
        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-4">
        <div><b>1. Vendite</b><br/><span className="text-slate-500">Registra le vendite in negozio e acquisisci il CSV vending.</span></div>
        <div><b>2. Giacenze</b><br/><span className="text-slate-500">Controlla le scorte operative e le anomalie.</span></div>
        <div><b>3. Ordine</b><br/><span className="text-slate-500">Salva l’ordine fornitore; PDF ed Excel sono facoltativi.</span></div>
        <div><b>4. Carico</b><br/><span className="text-slate-500">Collega la ricezione all’ordine e aggiorna il magazzino.</span></div>
        </div>
      </details>
      {savedBatchKey && <p className="mb-4 rounded border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-900">Ordine fornitore confermato. Riferimento per Carico Merce: <code className="break-all select-all">{savedBatchKey}</code></p>}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6">
        <KpiCard label="Articoli nell’ordine" value={formatNum(ordiniCategoria.length)} />
        <KpiCard label="Valore listino" value={formatEur(totaleCategoria)} tone="success" />
        <KpiCard label="Da controllare" value={formatNum((data?.riepilogo_stati?.["CONTROLLO MANUALE"] || 0) + (data?.n_anomalie_stock || 0))} tone="warning" />
        <KpiCard label="Pezzi già ordinati" value={formatNum(pendingPieces)} />
      </div>
      <p className="mb-4 text-sm text-slate-600">Costo acquisto stimato: <b>{missingCosts ? missingCosts === ordiniCategoria.length ? "non disponibile" : `${formatEur(knownCost)} (parziale)` : formatEur(knownCost)}</b>{missingCosts ? ` · ${missingCosts} articoli senza costo unitario` : ""}.</p>

      {data && <Card className="mb-5 p-4" data-testid="ao-order-review">
        <h2 className="text-lg font-bold text-slate-900">Controllo sviste sull’ordine</h2>
        <p className="mt-1 text-sm text-slate-600">La previsione alternativa confronta la bozza con l’andamento delle vendite e il rischio prima della consegna. Sono segnali da verificare: non cambiano la bozza né autorizzano quantità automaticamente.</p>
        {!scheduleReady && <p className="mt-2 text-sm text-amber-800">Calendario fornitore incompleto: il controllo mostra gli andamenti delle vendite, ma sospende il confronto delle quantità.</p>}
        {supplierChanged ? <p className="mt-3 text-sm font-semibold text-amber-800">Dati di pianificazione modificati. Ricalcola per aggiornare il controllo.</p>
          : comparisonError ? <p role="status" className="mt-3 text-sm font-semibold text-amber-800">Controllo non disponibile: {comparisonError}</p>
          : !comparison ? <p className="mt-3 text-sm text-slate-600">Controllo in corso…</p>
          : reviewAlerts.length ? <>
            <p className="mt-3 text-sm font-semibold text-amber-900">{reviewAlerts.length} {reviewAlerts.length === 1 ? "articolo da verificare" : "articoli da verificare"} prima di salvare l’ordine.</p>
            <ul className="mt-2 space-y-2" data-testid="ao-review-alerts">{reviewAlerts.slice(0, 10).map(alert => <li key={alert.codice} data-testid={`ao-review-${alert.codice}`} className={`rounded border p-3 text-sm ${alert.priority === 3 ? "border-red-300 bg-red-50 text-red-950" : "border-amber-300 bg-amber-50 text-amber-950"}`}>
              <b>{alert.descrizione}</b> <span className="font-mono text-xs">{alert.codice}</span>
              <ul className="mt-1 list-disc pl-5">{alert.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>
            </li>)}</ul>
            {reviewAlerts.length > 10 && <p className="mt-2 text-sm text-slate-700">Altri {reviewAlerts.length - 10} articoli da verificare. Rivedi il confronto dettagliato qui sotto.</p>}
          </> : <p className="mt-3 text-sm text-slate-600">Nessuna segnalazione dai controlli disponibili.</p>}
      </Card>}

      <Card className="mb-5 p-4" data-testid="ao-need-simulation">
        <h2 className="text-lg font-bold text-slate-900">Quanti pezzi potrebbero servire?</h2>
        <p className="mt-1 text-sm text-slate-600">Scegli quanti giorni vuoi vedere. La stima usa le vendite passate e le scorte attuali di negozio e distributore automatico. Mostra anche i pezzi che potrebbero mancare. Non cambia ordini, impostazioni o scorte.</p>
        <div className="mt-3 flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1 text-sm font-semibold text-slate-700" htmlFor="ao-need-days">Quanti giorni vuoi vedere?
            <select id="ao-need-days" data-testid="ao-need-days" value={needDays} onChange={event => { setNeedDays(event.target.value); setNeedResult(null); setNeedError(""); }} className="rounded border border-slate-300 bg-white px-3 py-2">
              <option value="7">7 giorni</option>
              <option value="14">14 giorni</option>
              <option value="30">30 giorni</option>
            </select>
          </label>
          <button type="button" data-testid="ao-need-simulate" onClick={simulateNeed} disabled={needLoading} className="rounded bg-slate-900 px-4 py-2 text-sm font-semibold text-white disabled:opacity-40">{needLoading ? "Calcolo in corso…" : "Mostra la stima"}</button>
        </div>
        {needError && <p role="alert" data-testid="ao-need-error" className="mt-3 text-sm font-semibold text-red-700">{needError}</p>}
        {needResult && <div data-testid="ao-need-result" className="mt-4 border-t border-slate-200 pt-4">
          {needResult.data_quality && needResult.data_quality !== "DATI_AFFIDABILI" && <p role="status" className="mb-2 rounded border border-amber-300 bg-amber-50 p-2 text-sm text-amber-900">Attenzione: {dataQuality(needResult.data_quality)}. Controlla vendite e scorte prima di usare questa stima.</p>}
          <p className="text-sm text-slate-600">Totale stimato per tutti i {needResult.giorni} giorni, dal {receiptDateLabel(needResult.forecast_start)} al {receiptDateLabel(needResult.forecast_end)} · {needResult.summary?.products ?? needResult.rows.length} articoli. I numeri sono arrotondati: la somma dei giorni mostrati può differire dal totale mostrato.</p>
          <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-4">
            <KpiCard label="Pezzi richiesti in negozio" value={forecastNumber(needResult.summary?.demand_shop)} />
            <KpiCard label="Pezzi richiesti nel distributore" value={forecastNumber(needResult.summary?.demand_vending)} />
            <KpiCard label="Pezzi che potrebbero mancare in negozio" value={forecastNumber(needResult.summary?.unmet_shop)} tone="warning" />
            <KpiCard label="Pezzi che potrebbero mancare nel distributore" value={forecastNumber(needResult.summary?.unmet_vending)} tone="warning" />
          </div>
          <p className="mt-2 text-sm text-slate-700">Articoli che potrebbero finire: <b>{formatNum(needResult.summary?.products_at_risk)}</b>. I numeri sono stime, non indicano quanti pezzi ordinare.</p>
          <label className="mt-4 flex max-w-md flex-col gap-1 text-sm font-semibold text-slate-700" htmlFor="ao-need-search">Cerca articolo
            <input id="ao-need-search" data-testid="ao-need-search" type="search" value={needQuery} onChange={event => setNeedQuery(event.target.value)} placeholder="Codice o descrizione" className="rounded border border-slate-300 px-3 py-2 font-normal" />
          </label>
          <div className="mt-3 max-h-[34rem] overflow-auto rounded border border-slate-200">
            {needRows.map(row => <div key={row.codice} className="border-b border-slate-200 p-3 last:border-b-0" data-testid={`ao-need-row-${row.codice}`}>
              <button type="button" aria-expanded={needExpandedCode === row.codice} aria-controls={`ao-need-daily-${row.codice}`} onClick={() => setNeedExpandedCode(current => current === row.codice ? "" : row.codice)} className="w-full text-left text-sm text-slate-800">
                <span className="font-bold">{row.descrizione || row.codice}</span> <span className="font-mono text-slate-500">{row.codice}</span>
                <span className="block text-slate-600">Scorta attuale: negozio {formatNum(row.giacenza_negozio)}, distributore {formatNum(row.giacenza_vending)}.</span>
                <span className="block text-slate-600">Totale stimato nei {needResult.giorni} giorni: {forecastPieces(row.totals?.demand_shop)} in negozio e {forecastPieces(row.totals?.demand_vending)} nel distributore.</span>
                <span className="block text-slate-600">Di questi, potrebbero mancare {forecastPieces(row.totals?.unmet_shop)} in negozio e {forecastPieces(row.totals?.unmet_vending)} nel distributore.</span>
                {(row.stockout_shop_date || row.stockout_vending_date) && <span className="block font-semibold text-amber-800">Prima possibile mancanza: {row.stockout_shop_date ? `in negozio il ${receiptDateLabel(row.stockout_shop_date)}` : ""}{row.stockout_shop_date && row.stockout_vending_date ? "; " : ""}{row.stockout_vending_date ? `nel distributore il ${receiptDateLabel(row.stockout_vending_date)}` : ""}.</span>}
              </button>
              {needExpandedCode === row.codice && <div id={`ao-need-daily-${row.codice}`} data-testid={`ao-need-daily-${row.codice}`} className="mt-3 overflow-x-auto">
                <p className="mb-2 text-sm font-semibold text-slate-700">Stima giorno per giorno: ogni riga riguarda un solo giorno.</p>
                {(row.data_issues || []).length > 0 && <p className="mb-2 text-xs font-semibold text-amber-800">Alcune vendite di questo articolo vanno controllate prima di usare la stima.</p>}
                <table className="w-full min-w-[820px] text-right text-xs">
                  <thead><tr className="border-b bg-slate-50 text-slate-700"><th className="p-2 text-left">Giorno</th><th className="p-2">Richiesti negozio</th><th className="p-2">Richiesti distributore</th><th className="p-2">Merce in arrivo</th><th className="p-2">Scorta negozio a fine giorno</th><th className="p-2">Scorta distributore a fine giorno</th><th className="p-2">Potrebbero mancare in negozio</th><th className="p-2">Potrebbero mancare nel distributore</th></tr></thead>
                  <tbody>{(row.daily || []).map(day => <tr key={day.date} className="border-b last:border-b-0"><th className="p-2 text-left font-normal">{receiptDateLabel(day.date)}</th><td className="p-2">{forecastNumber(day.demand_shop)}</td><td className="p-2">{forecastNumber(day.demand_vending)}</td><td className="p-2">{formatNum(day.receipt_shop)}</td><td className="p-2">{forecastNumber(day.stock_shop_end)}</td><td className="p-2">{forecastNumber(day.stock_vending_end)}</td><td className="p-2">{forecastNumber(day.unmet_shop)}</td><td className="p-2">{forecastNumber(day.unmet_vending)}</td></tr>)}</tbody>
                </table>
                <details className="mt-3 text-xs text-slate-600"><summary className="cursor-pointer font-semibold">Come è stata fatta questa stima?</summary><p className="mt-2">Nei {row.availability_coverage?.history_days ?? "?"} giorni passati usati per la stima, possiamo ricostruire la scorta del negozio in {row.availability_coverage?.shop_known_days ?? "?"} giorni e quella del distributore in {row.availability_coverage?.vending_known_days ?? "?"} giorni. Per il negozio: {forecastQuality(row.quality?.shop)}. Per il distributore: {forecastQuality(row.quality?.vending)}.</p></details>
              </div>}
            </div>)}
            {needRows.length === 0 && <p className="p-3 text-sm text-slate-500">Nessun articolo trovato.</p>}
          </div>
          {(needResult.notes || []).map((note, index) => <p key={index} className="mt-2 text-xs text-slate-600">{note}</p>)}
        </div>}
      </Card>

      <div className="flex flex-wrap gap-3 mb-4">
        <button data-testid="ao-refresh" onClick={() => load(true)} disabled={loading} className="border border-slate-300 bg-white text-slate-900 rounded-md px-4 py-2 text-sm hover:bg-slate-50 transition-colors disabled:opacity-40">{loading ? "Calcolo…" : "Ricalcola"}</button>
        <button data-testid="ao-pdf" onClick={() => downloadOrder("pdf")} disabled={!ordiniCategoria.length || invalidRows.length > 0 || (excessRows.length > 0 && !savedCurrentBatch) || supplierChanged || Boolean(error)} className="border border-slate-900 bg-white text-slate-900 rounded-md px-4 py-2 text-sm hover:bg-slate-50 transition-colors disabled:opacity-40">
          Esporta PDF fornitore
        </button>
        <button data-testid="ao-excel" onClick={() => downloadOrder("excel")} disabled={!ordiniCategoria.length || invalidRows.length > 0 || (excessRows.length > 0 && !savedCurrentBatch) || supplierChanged || Boolean(error)} className="border border-slate-900 bg-white text-slate-900 rounded-md px-4 py-2 text-sm hover:bg-slate-50 transition-colors disabled:opacity-40">
          Esporta Excel fornitore
        </button>
        <button data-testid="ao-conferma" onClick={() => { setAcknowledgeReview(false); setAcknowledgeExcess(false); setAcknowledgePartial(false); setPartialReason(""); setConfirmOpen(true); }} disabled={!allRighe.length || confirming || alreadyConfirmed || supplierChanged || Boolean(error) || invalidRows.length > 0 || data?.data_quality === "DATI_INCOERENTI" || (orderPolicy === "AUTO_ORDER_3_1" && (!comparison?.operational_ready || !comparison?.policy_snapshot_key))} title={alreadyConfirmed ? "Proposta gia confermata" : invalidRows.length ? "Correggi le quantità e i lotti" : supplierChanged ? "Ricalcola dopo la modifica dei dati" : ""} className="bg-slate-900 text-white rounded-md px-4 py-2 text-sm hover:bg-slate-800 transition-colors disabled:opacity-40">
          {confirming ? "Salvataggio..." : alreadyConfirmed ? "Ordine fornitore salvato" : "Salva ordine fornitore"}
        </button>
        <button data-testid="ao-toggle-excluded" onClick={() => setMostraEsclusi(v => !v)} className="border border-slate-300 bg-white text-slate-900 rounded-md px-4 py-2 text-sm hover:bg-slate-50 transition-colors">
          {mostraEsclusi ? "Nascondi esclusi" : `Mostra esclusi (${esclusiCategoria.length})`}
        </button>
      </div>
      <Card className="mb-4 p-4">
        <div className="mb-2 text-sm font-semibold text-slate-700">Categorie da includere nell’ordine</div>
        <div className="flex flex-wrap gap-2" data-testid="ao-category-bar">
          {categorieDisponibili.map(category => {
            const included = !excludedCategories.includes(category);
            const count = draftRows.filter(row => row.categoria === category).length;
            return <button key={category} type="button" data-testid={`ao-category-${category}`} aria-pressed={included}
              onClick={() => setExcludedCategories(current => included ? [...current, category] : current.filter(item => item !== category))}
              className={`rounded-full border px-3 py-1.5 text-xs font-semibold ${included ? "border-emerald-500 bg-emerald-50 text-emerald-900" : "border-slate-300 bg-white text-slate-500"}`}>
              {included ? "✓ " : "+ "}{shortCategory(category)} ({count})
            </button>;
          })}
        </div>
        <p className="mt-2 text-xs text-slate-500">Le categorie spente sono escluse dalla bozza, dal PDF e dall’Excel. Riattivale per ripristinare gli articoli proposti.</p>
      </Card>
      {invalidRows.length > 0 && <p role="alert" className="mb-4 text-sm font-semibold text-red-700">Quantità non valide: {invalidRows.map(row => {
        const quantity = Number(row.qta_da_ordinare);
        const lot = Math.max(1, Number(row.lotto_ordine) || 1);
        if (!Number.isInteger(quantity) || quantity <= 0 || quantity % lot !== 0) return `${row.codice} (multipli del lotto ${lot})`;
        return `${row.codice} (massimo integrativo ${row.quantita_integrativa_massima || 0})`;
      }).join(", ")}.</p>}
      {excessRows.length > 0 && <p role="status" className="mb-4 text-sm font-semibold text-amber-800">{excessRows.length} quantità superiori alla proposta 3.1. Apri «Salva ordine fornitore» per confermarle. PDF ed Excel saranno disponibili dopo il salvataggio.</p>}
      {supplierChanged && <p role="alert" className="mb-4 text-sm font-semibold text-amber-800">Dati di pianificazione modificati: ricalcola Auto-Order per aggiornare la proposta.</p>}
      {pilotCaptureError && <p role="alert" className="mb-4 text-sm font-semibold text-red-800">{pilotCaptureError}</p>}
      {!supplierChanged && comparison?.rows?.some(row => row.rischio_prima_arrivo_pendente) && <div role="alert" data-testid="ao-urgent-delivery-risk" className="mb-4 rounded border border-red-300 bg-red-50 p-3 text-sm text-red-900">
        <p className="font-bold">Controllo urgente: scorta prevista in esaurimento prima della fornitura pendente.</p>
        <ul className="mt-1 list-disc pl-5">{comparison.rows.filter(row => row.rischio_prima_arrivo_pendente).map(row => <li key={row.codice}>{row.descrizione || row.codice}: rischio {receiptDateLabel(row.data_rischio_esaurimento)}, arrivo previsto {receiptDateLabel(row.data_prossima_consegna)}.{row.ordine_ordinario_troppo_tardi ? " Un nuovo ordine ordinario arriverebbe dopo la data di rischio." : ""}</li>)}</ul>
        <p className="mt-1">Contatta il fornitore per anticipare la consegna e verifica se puoi redistribuire scorte già disponibili.</p>
        <p className="mt-1 text-xs">Verifica manualmente la scorta del giorno di consegna: l’ora di arrivo non è nota e la simulazione non stima le vendite restanti di oggi.</p>
      </div>}
      {data?.data_quality && <p className={`mb-4 rounded border p-3 text-sm ${data.data_quality === "DATI_AFFIDABILI" ? "border-emerald-200 bg-emerald-50 text-emerald-900" : "border-amber-300 bg-amber-50 text-amber-900"}`}>Qualità dati: <b>{data.data_quality.replaceAll("_", " ")}</b>. {data.data_quality === "DATI_INCOERENTI" ? "Correggi le anomalie di forniture prima di confermare." : data.data_quality === "DATI_PARZIALI" ? "Verifica le vendite native e gli articoli segnalati prima di procedere." : "Vendite e giacenze operative disponibili nel database."}</p>}
      {data?.giorni_ritardo_dati > 1 && <p className="mb-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">Ultima vendita nativa registrata {data.giorni_ritardo_dati} giorni fa. Verifica che le vendite siano aggiornate prima di confermare.</p>}

      {suppliesError && <p role="alert" data-testid="ao-supplies-error" className="mb-4 rounded border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">{suppliesError}</p>}
      {pendingOrders.length > 0 && <Card className="mb-4 p-4">
        <h2 className="mb-2 text-base font-bold">Forniture pendenti ({pendingOrders.length})</h2>
        <p className="mb-3 text-xs text-slate-600">L’arrivo previsto indica solo una consegna futura. Se la merce è già arrivata, cerca il carico registrato: la sua data effettiva verrà conservata senza aggiornare di nuovo il magazzino.</p>
        <div className="space-y-3">
          {pendingOrders.map(batch => <div key={batch.batch_key} className="grid gap-2 rounded border border-slate-200 p-3 text-sm md:grid-cols-[minmax(0,1fr)_auto_auto_auto] md:items-center">
            <div className="min-w-0"><div className="font-mono text-xs break-all">{batch.batch_key}</div><div className="text-slate-500">{batch.stato} · {(batch.righe || []).reduce((sum, row) => sum + Math.max(0, Number(row.quantita_ordinata ?? row.quantita ?? 0) - Number(row.quantita_ricevuta || 0)), 0)} pezzi residui</div></div>
            <label className="text-xs text-slate-600">Arrivo previsto (futuro) <input type="date" aria-label={`Arrivo previsto ${batch.batch_key}`} value={(deliveryDrafts[batch.batch_key]?.version === (batch.version || 0) ? deliveryDrafts[batch.batch_key].date : batch.data_consegna_prevista) ?? ""} onChange={event => setDeliveryDrafts(current => ({ ...current, [batch.batch_key]: { version: batch.version || 0, date: event.target.value } }))} className="ml-2 rounded border px-2 py-1 text-sm" /></label>
            <button type="button" onClick={() => updateSupply(batch)} disabled={deliveryDrafts[batch.batch_key]?.version !== (batch.version || 0) || !deliveryDrafts[batch.batch_key]?.date} className="rounded border border-slate-300 px-3 py-2 disabled:opacity-40">Salva previsione</button>
            {batch.stato === "CONFERMATO" || batch.stato === "CREATO" ? <button type="button" onClick={() => updateSupply(batch, "INVIATO")} className="rounded bg-slate-900 px-3 py-2 text-white">Segna inviato</button> : <span />}
            <div className="flex flex-wrap gap-2 md:col-span-4">
              <button type="button" onClick={() => findExistingReceipts(batch)} className="rounded border border-slate-300 px-3 py-2">Merce già arrivata? Cerca carico</button>
              {["CREATO", "CONFERMATO", "INVIATO"].includes(batch.stato) && <button type="button" onClick={() => window.confirm(`Confermi che la fornitura ${batch.batch_key} non è da considerare pendente? Verifica prima che non sia stata effettivamente consegnata senza collegamento. Resterà nello storico come annullata.`) && updateSupply(batch, "ANNULLATO")} className="rounded border border-red-300 px-3 py-2 text-red-700">Annulla fornitura</button>}
              {(receiptCandidates[batch.batch_key] || []).map(receipt => <div key={receipt.ricezione_id} className="w-full rounded bg-amber-50 p-2 text-xs text-amber-950">
                <div><b>{receipt.file_sorgente || "Carico esistente"}</b> · ricevuto il {receiptDateLabel(receipt.data)} · {receipt.righe_coincidenti}/{receipt.righe_ordine} codici · {receipt.pezzi_caricati}/{receipt.pezzi_ordinati} pezzi</div>
                <div>Mancanti: {Object.entries(receipt.mancanti || {}).map(([code, qty]) => `${code} ${qty}`).join(", ") || "nessuno"} · Extra: {Object.entries(receipt.extra || {}).map(([code, qty]) => `${code} ${qty}`).join(", ") || "nessuno"}</div>
                <div>Verifica il documento fornitore prima di collegare: un carico simile può comparire su più ordini.</div>
                <button type="button" onClick={() => closeWithExistingReceipt(batch, receipt)} className="mt-1 rounded bg-amber-900 px-2 py-1 text-white">Collega e chiudi senza nuovo carico</button>
              </div>)}
              {receiptCandidates[batch.batch_key]?.length === 0 && <span className="text-xs text-slate-500">Nessun carico compatibile trovato.</span>}
            </div>
          </div>)}
        </div>
      </Card>}

      <Card className="mb-4 p-4">
        <div className="flex flex-col gap-2">
          <label htmlFor="ao-add-product" className="text-sm font-semibold text-slate-700">Cerca e aggiungi un prodotto</label>
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start">
            <div className="relative min-w-0 flex-1">
              <input
                id="ao-add-product"
                data-testid="ao-add-product"
                type="search"
                role="combobox"
                aria-autocomplete="list"
                aria-expanded={productSearchResults.length > 0}
                aria-controls="ao-product-results"
                autoComplete="off"
                value={productSearch}
                onChange={event => {
                  setProductSearch(event.target.value);
                  setSelectedToAdd("");
                  setManualQuantity("");
                }}
                onKeyDown={handleProductSearchKeyDown}
                placeholder="Scrivi codice, descrizione o categoria…"
                className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-200"
              />
              {productSearchResults.length > 0 ? (
                <div id="ao-product-results" role="listbox" data-testid="ao-product-results" className="absolute z-30 mt-1 max-h-80 w-full overflow-y-auto rounded-md border border-slate-200 bg-white p-1 shadow-lg">
                  {productSearchResults.map(row => (
                    <button
                      key={row.codice}
                      type="button"
                      role="option"
                      aria-selected="false"
                      data-testid={`ao-product-result-${row.codice}`}
                      onClick={() => selectProduct(row)}
                      disabled={!canManuallyAdd(row)}
                      className="flex w-full items-center justify-between gap-3 rounded px-3 py-2 text-left text-sm hover:bg-slate-100 focus:bg-slate-100 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                    >
                      <span className="min-w-0">
                        <span className="block font-mono font-bold text-slate-900">{row.codice}</span>
                        <span className="block truncate text-slate-600">{row.descrizione}</span>
                      </span>
                      <span className="shrink-0 text-xs text-slate-500">{shortCategory(row.categoria)} · negozio {formatNum(row.giacenza_negozio || 0)} · {draftCodes.has(row.codice) ? "già nella bozza" : excludedCategories.includes(row.categoria) ? "categoria esclusa" : canManuallyAdd(row) ? `lotto ${formatNum(row.lotto_ordine || 1)}` : row.motivo || row.stato}</span>
                    </button>
                  ))}
                </div>
              ) : null}
              {productSearch.trim() && !selectedToAdd && productSearchResults.length === 0 ? (
                <p data-testid="ao-product-no-results" className="mt-2 text-xs text-slate-500">Nessun prodotto trovato nel catalogo ordinabile. Cerca il codice esatto o verifica il prodotto in Magazzino.</p>
              ) : null}
            </div>
            <label className="flex flex-col gap-1 text-xs font-semibold text-slate-600">Quantità
              <input data-testid="ao-manual-quantity" type="number" min="1" step="1" value={manualQuantity} onChange={event => setManualQuantity(event.target.value)} disabled={!selectedToAdd} className="w-28 rounded border border-slate-300 px-2 py-2 text-right font-mono text-sm disabled:bg-slate-50" />
            </label>
            <button type="button" data-testid="ao-add-product-btn" onClick={() => addRow()} disabled={!selectedToAdd} className="inline-flex items-center justify-center gap-2 rounded-md bg-slate-900 px-4 py-2 text-sm text-white hover:bg-slate-800 disabled:opacity-40">
              <Plus size={16} /> Aggiungi all’ordine
            </button>
          </div>
          <p className="text-xs text-slate-500">Seleziona il prodotto, indica una quantità multipla del lotto e aggiungilo. Il calcolo legge le giacenze reali, i carichi merce completati e le vendite registrate: la fornitura già arrivata viene quindi considerata disponibile e ciò che è stato venduto viene sottratto dalla previsione. Una fornitura senza data affidabile resta invece da verificare.</p>
        </div>
      </Card>

      {error && (
        <div data-testid="ao-error" role="alert" className="mb-4 flex items-center justify-between gap-4 rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
          <span>{error}</span>
          <button onClick={load} disabled={loading} className="font-semibold underline disabled:opacity-40">Riprova</button>
        </div>
      )}

      <Card className="mb-4 p-4" data-testid="ao-planning-comparison">
        <div className="mb-4 rounded-lg border border-sky-200 bg-sky-50 p-3" data-testid="ao-coverage-setting">
          <label htmlFor="ao-coverage-days" className="block text-sm font-bold text-slate-900">Quanti giorni vuoi coprire dopo la consegna?</label>
          <p className="mb-2 text-xs text-slate-600">La previsione considera anche i giorni di attesa fino alla consegna. Cambiare questo valore ricalcola la bozza, senza creare un ordine.</p>
          <div className="flex flex-wrap items-center gap-2">
            <input id="ao-coverage-days" data-testid="ao-coverage-days" type="number" min="1" max="364" step="1" value={coverageDays} onChange={event => setCoverageDays(event.target.value)} className="w-24 rounded border border-slate-300 px-2 py-2 text-right text-sm" />
            <span className="text-sm text-slate-700">giorni dopo la consegna</span>
            <button type="button" data-testid="ao-save-coverage" disabled={coverageSaving || loading || Number(coverageDays) === Number(data?.parametri?.GIORNI_COPERTURA_TARGET || 14)} onClick={saveCoverage} className="rounded bg-slate-900 px-3 py-2 text-sm font-semibold text-white disabled:opacity-40">{coverageSaving ? "Salvataggio…" : "Applica e ricalcola"}</button>
          </div>
          <p className="mt-2 text-xs text-slate-600">Previsore ML: {comparison?.ml_enabled_after_backtest ? "abilitato dopo verifica; ogni articolo lo usa solo se supera il riferimento nel proprio backtest" : "in valutazione; il calcolo operativo resta sul metodo attuale"}.</p>
        </div>
        <button type="button" data-testid="ao-toggle-planning" aria-expanded={planningOpen} aria-controls="ao-planning-content" onClick={() => setPlanningOpen(open => !open)} className="flex w-full items-center justify-between gap-3 text-left text-lg font-bold text-slate-900">
          Previsione e pianificazione <ChevronDown size={20} className={`shrink-0 transition-transform ${planningOpen ? "rotate-180" : ""}`} />
        </button>
        <div id="ao-planning-content" hidden={!planningOpen}>
        <p className="mt-1 text-sm text-slate-600">Il confronto 3.1 usa le vendite registrate, le scorte reali, le consegne e le ricariche vending. Il periodo impostato parte dalla consegna prevista. Il modello ML può proporre quantità solo dopo un backtest favorevole. Le conferme vengono ricalcolate dal backend. Nessun acquisto è automatico.</p>
        {comparison?.delivery_schedule && <div data-testid="ao-friday-schedule" className="mt-2 rounded border border-sky-200 bg-sky-50 p-3 text-sm text-slate-800">
          <p><b>Ordine settimanale tabacchi:</b> preferibilmente lunedì, entro mercoledì alle <b>11:00</b> (ora italiana) per ricevere venerdì della stessa settimana.</p>
          <p>Consegna ordinaria proposta: <b>{comparison.delivery_schedule.delivery_date}</b>. Termine ultimo per questa consegna: <b>{new Date(comparison.delivery_schedule.cutoff_datetime).toLocaleString("it-IT", { timeZone: "Europe/Rome" })}</b>.</p>
          {comparison.delivery_schedule.late_for_this_friday && <p className="font-semibold text-amber-800">Scadenza della settimana superata: la previsione considera il venerdì successivo.</p>}
          <p className="text-xs text-slate-600">Il calendario considera la regola ordinaria, non festività o chiusure straordinarie del fornitore. Non indica un'ora effettiva di consegna.</p>
        </div>}
        <div className="mt-3 flex flex-wrap items-center gap-2" data-testid="ao-policy-selector">
          <button type="button" data-testid="ao-use-3-1" aria-pressed={orderPolicy === "AUTO_ORDER_3_1"} disabled={!comparison?.operational_ready || loading} onClick={() => applyPolicy("AUTO_ORDER_3_1")} className={`rounded border px-3 py-2 text-sm font-semibold disabled:opacity-40 ${orderPolicy === "AUTO_ORDER_3_1" ? "border-emerald-700 bg-emerald-50 text-emerald-900" : "border-slate-300"}`}>Usa Auto-Order 3.1</button>
          <button type="button" data-testid="ao-use-2" aria-pressed={orderPolicy === "AUTO_ORDER_2"} disabled={loading} onClick={() => applyPolicy("AUTO_ORDER_2")} className={`rounded border px-3 py-2 text-sm font-semibold ${orderPolicy === "AUTO_ORDER_2" ? "border-slate-900 bg-slate-100" : "border-slate-300"}`}>Fallback 2.0</button>
          <span className="text-xs font-semibold text-slate-600">Bozza attiva: {orderPolicy === "AUTO_ORDER_3_1" ? "3.1 — validazione al salvataggio" : "2.0"}</span>
        </div>
        {comparison && !comparison.operational_ready && <div className="mt-2 rounded border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900" data-testid="ao-policy-blockers">
          <b>3.1 non ancora attivabile per gli ordini reali.</b>
          <ul className="mt-1 list-disc pl-4">{(comparison.operational_blockers || []).map((reason, i) => <li key={i}>{reason}</li>)}</ul>
          <p className="mt-1">Risolvi le segnalazioni elencate; nel frattempo resta disponibile 2.0. Il passaggio a 3.1 non avviene mai silenziosamente durante una bozza già modificata.</p>
        </div>}
        {comparisonError && <p className="mt-2 text-sm text-amber-700">{comparisonError}</p>}
        {comparison && !supplierChanged && <>
          <div className="mt-3 grid grid-cols-2 gap-2 text-sm md:grid-cols-4">
            <div>Rischio esaurimento <b>{comparison.summary.stockout_risk}</b></div>
            <div>Ordini integrativi <b>{comparison.summary.supplementary_orders}</b></div>
            <div>Già in arrivo <b>{comparison.summary.already_on_order}</b></div>
            <div>Da ricaricare vending <b>{comparison.summary.vending_refills}</b></div>
            <div>Quantità 2.0 <b>{formatNum(comparison.summary.pieces_2)}</b></div>
            <div>3.1 calcolata <b>{formatNum(comparison.summary.pieces_3_calculated ?? comparison.summary.pieces_3)}</b></div>
            <div>3.1 ordinabile <b>{formatNum(comparison.summary.pieces_3)}</b></div>
            <div>3.1 sospesa dai controlli <b>{formatNum(comparison.summary.pieces_3_blocked ?? 0)}</b>{comparison.summary.products_3_blocked ? ` · ${comparison.summary.products_3_blocked} ${comparison.summary.products_3_blocked === 1 ? "articolo" : "articoli"}` : ""}</div>
            {comparison.summary.simulated_stockouts_2 != null && <div>Rotture simulate 2.0 / 3.1 <b>{comparison.summary.simulated_stockouts_2} / {comparison.summary.simulated_stockouts_3}</b></div>}
            {comparison.summary.mean_positive_ending_stock_2 != null && <div>Giacenza finale media 2.0 / 3.1 <b>{formatNum(comparison.summary.mean_positive_ending_stock_2, 1)} / {formatNum(comparison.summary.mean_positive_ending_stock_3, 1)}</b></div>}
            <div>Dati da verificare <b>{comparison.summary.insufficient_data}</b></div>
            <div>Costo noto 3.1 <b>{formatEur(comparison.summary.known_purchase_cost)}</b>{comparison.summary.missing_purchase_costs ? ` · ${comparison.summary.missing_purchase_costs} senza costo` : ""}</div>
          </div>
          <p className="mt-2 text-xs text-slate-600">La quantità calcolata è il risultato matematico prima dei controlli e può basarsi su dati da verificare. La quantità ordinabile è quella che il backend può accettare; i motivi di sospensione sono nel dettaglio di ogni articolo.</p>
          <p className="mt-2 text-xs text-slate-500">{comparison.native_history_days} giorni tra la prima e l’ultima evidenza nativa nella finestra di 90 giorni. {comparison.delivery_schedule ? "La previsione usa il calendario di consegna del venerdì." : "La data di arrivo del nuovo ordine dipende dal lead time configurato."}</p>
          {comparison.legacy_vending_reconciliation?.matched_rows > 0 ? <p data-testid="ao-vending-reconciled" className="mt-2 text-xs text-emerald-800">
            Storico vending verificato: {comparison.legacy_vending_reconciliation.canonical_events} vendite effettive ricostruite dal registro CSV; {comparison.legacy_vending_reconciliation.duplicate_copies} copie di import ripetuti escluse dalla previsione. Giacenze e incassi invariati.
          </p> : null}
          <div className="mt-3 max-h-80 overflow-y-auto rounded border">
            {comparison.rows.map(row => <details key={row.codice} className="border-b px-3 py-2 text-sm last:border-b-0" data-testid={`ao-comparison-${row.codice}`}>
              <summary className="cursor-pointer"><span className="font-mono">{row.codice}</span> · {row.descrizione} · <b>2.0 {row.quantita_2}</b> / <b>3.1 calcolata {row.quantita_calcolata_3_1 ?? row.quantita_suggerita}</b> / <b>ordinabile {row.quantita_ordinabile_3_1 ?? row.quantita_suggerita}</b> · {row.metodo_previsione}{row.rischio_prima_arrivo_pendente ? " · CONTROLLO URGENTE" : ""}{row.data_rischio_esaurimento ? ` · rischio ${row.data_rischio_esaurimento}` : ""}</summary>
              <div className="mt-2 space-y-1 text-slate-600">
                {(row.motivi_blocco_3_1 || []).length > 0 && <p className="font-semibold text-amber-800">Motivi blocco 3.1: {row.motivi_blocco_3_1.join(", ")}</p>}
                <p>{row.motivazione}</p>
                <p>Negozio {formatNum(row.domanda_negozio_gg, 2)}/gg · Vending {formatNum(row.domanda_vending_gg, 2)}/gg · Sicurezza {row.scorta_sicurezza} · Posizione {row.inventory_position} · Trasferimento vending {row.planned_vending_transfer}</p>
                <p>Qualità: {row.qualita_previsione} · Classe: {row.classe_rotazione} · Modello negozio: {row.metodo_negozio} · Modello vending: {row.metodo_vending}</p>
                {row.simulazione_2 && <p>Fine orizzonte 2.0: {formatNum(row.simulazione_2.ending_stock, 1)} pezzi; 3.1: {formatNum(row.simulazione_3.ending_stock, 1)} pezzi. Rischio 2.0: {row.simulazione_2.stockout_date || "nessuno"}; 3.1: {row.simulazione_3.stockout_date || "nessuno"}.</p>}
                {Object.keys(row.backtest_negozio || {}).length > 0 && <p>Backtest negozio MAE: {Object.entries(row.backtest_negozio).map(([name, score]) => `${name} ${score.mae}`).join(" · ")}</p>}
              </div>
            </details>)}
          </div>
          {Object.keys(comparison.summary.forecast_errors_by_class || {}).length > 0 && <p className="mt-2 text-xs text-slate-500">MAE medio negozio per classe: {Object.entries(comparison.summary.forecast_errors_by_class).map(([name, score]) => `${name} ${score.mean_shop_mae} (${score.products})`).join(" · ")}</p>}
        </>}
        </div>
      </Card>

      <div data-testid="ao-calculation-note" hidden={!planningOpen} className="mb-4 rounded-md border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-600">
        Domanda giornaliera: <b>{Math.round((data?.peso_breve ?? 0.7) * 100)}% ultimi {breveGg}gg + {Math.round((data?.peso_lungo ?? 0.3) * 100)}% ultimi {lungoGg}gg</b>{dataRiferimento ? <> fino al <b>{dataRiferimento}</b></> : null}.
        Il magazzino reale è la <b>giacenza negozio fisica</b> registrata nella WebApp. Il fabbisogno complessivo considera separatamente vending e forniture con data entro l'orizzonte. Il metodo 2.0 usa il target di {data?.parametri?.GIORNI_COPERTURA_TARGET || 14}gg; il confronto 3.1 copre {comparison?.coverage_days_after_delivery || data?.parametri?.GIORNI_COPERTURA_TARGET || 14}gg dopo la consegna prevista, con sicurezza ×{data?.fattore_sicurezza || 1.15}.
        Il calcolo interpreta i dati reali: giacenza e carichi completati rappresentano ciò che è arrivato, le vendite rappresentano ciò che è uscito e la domanda recente viene usata per stimare il fabbisogno futuro. Solo le forniture senza data futura affidabile richiedono verifica manuale. Il valore listino non rappresenta il costo di acquisto.
        Ogni articolo venduto negli ultimi {lungoGg}gg viene analizzato; senza vendite e con scorta sotto il lotto viene segnalato per controllo manuale. La scorta minima facoltativa si gestisce in Magazzino → Prodotti.
      </div>

      <div className="flex flex-col sm:flex-row sm:items-end gap-3 mb-4">
        <SearchBar data-testid="ao-search" value={query} onChange={setQuery} placeholder="Cerca codice, articolo, tipo o motivo…" className="flex-1 max-w-md" />
        <div className="ao-mobile-sort">
          <label htmlFor="ao-sort-field">Ordina per</label>
          <select id="ao-sort-field" data-testid="ao-sort-field" value={sortKey || ""} onChange={event => setSort(event.target.value)} className="rounded border border-slate-300 bg-white px-2 py-2 text-sm">
            <option value="totale">Valore listino</option>
            <option value="descrizione">Articolo</option>
            <option value="magazzino_reale_lordo">Scorta</option>
            <option value="venduto_lungo">Vendite recenti</option>
            <option value="copertura_gg">Copertura</option>
            <option value="quantita_in_arrivo">In arrivo</option>
            <option value="qta_da_ordinare">Da ordinare</option>
            <option value="stato">Esito</option>
          </select>
          <button type="button" data-testid="ao-sort-direction" aria-label={`Ordine ${sortDir === "asc" ? "crescente" : "decrescente"}; inverti direzione`} onClick={() => setSort(sortKey, sortDir === "asc" ? "desc" : "asc")} className="rounded border border-slate-300 bg-white px-3 py-2 text-sm">{sortDir === "asc" ? "↑" : "↓"}</button>
        </div>
        <span className="text-sm text-slate-500 self-center">{righe.length} risultati</span>
      </div>

      <Card className="overflow-hidden">
        <table className="data-table ao-table w-full">
          <thead><tr>
            <Th sortKey="descrizione" currentKey={sortKey} dir={sortDir} onClick={toggle}>Articolo</Th>
            <Th sortKey="magazzino_reale_lordo" currentKey={sortKey} dir={sortDir} onClick={toggle} align="right">Scorta</Th>
            <Th sortKey="venduto_lungo" currentKey={sortKey} dir={sortDir} onClick={toggle} align="right">Vend. {lungoGg}gg</Th>
            <Th sortKey="copertura_gg" currentKey={sortKey} dir={sortDir} onClick={toggle} align="right">Copertura</Th>
            <Th sortKey="quantita_in_arrivo" currentKey={sortKey} dir={sortDir} onClick={toggle} align="right">In arrivo</Th>
            <Th sortKey="qta_da_ordinare" currentKey={sortKey} dir={sortDir} onClick={toggle} align="right">Da ordinare</Th>
            <Th sortKey="stato" currentKey={sortKey} dir={sortDir} onClick={toggle}>Esito</Th>
          </tr></thead>
          <tbody>
            {loading && !data && <tr><td colSpan={7} className="text-center py-8 text-slate-400">Elaborazione…</td></tr>}
            {righe.map(r => (
              <Fragment key={r.codice}>
              <tr data-testid={`ao-row-${r.codice}`}>
                <td className="ao-product" data-label="Articolo">
                  <span className="ao-product-name" title={r.descrizione}>{r.descrizione}</span>
                    <span className="ao-product-meta"><span className="font-mono">{r.codice}</span> · {shortCategory(r.categoria)}{r.motivo?.startsWith("AGGIUNTO MANUALMENTE") ? " · AGGIUNTO MANUALMENTE" : ""}</span>
                </td>
                <td className={`ao-number ${(r.magazzino_reale_lordo || 0) <= 0 ? "text-red-600 font-bold" : ""}`} data-label="Scorta">{formatNum(r.magazzino_reale_lordo ?? 0)}</td>
                <td className="ao-number" data-label={`Vend. ${lungoGg}gg`}>{formatNum(r.venduto_lungo ?? r.venduto_30gg)}</td>
                <td className={`ao-number ${r.copertura_gg !== null && r.copertura_gg < coperturaMin ? "text-red-600 font-bold" : ""}`} data-label="Copertura">{r.copertura_gg === null ? "∞" : `${formatNum(r.copertura_gg)} gg`}</td>
                <td className="ao-number" data-label="In arrivo">{formatNum(r.quantita_in_arrivo || 0)}{r.quantita_senza_data ? <span className="text-amber-700" title={`${r.quantita_senza_data} pezzi senza data futura affidabile`}> ⚠</span> : null}</td>
                <td className="ao-number" data-label="Da ordinare">
                  {draftCodes.has(r.codice) ? <input data-testid={`ao-quantity-${r.codice}`} type="number" min="1" step="1" value={r.qta_da_ordinare} onChange={e => changeQuantity(r.codice, e.target.value)} className="w-20 rounded border border-slate-300 px-2 py-1 text-right font-mono font-bold" aria-label={`Quantità ${r.descrizione}`} /> : "—"}
                </td>
                <td className="ao-outcome" data-label="Esito">
                  <div className="ao-outcome-line">
                    <Badge tone={r.stato === "ORDINA ORA" ? "error" : r.stato === "MONITORA" || r.stato === "CONTROLLO MANUALE" ? "warning" : r.stato === "ANOMALIA" ? "error" : "info"}>{r.stato}</Badge>
                    {draftCodes.has(r.codice) ? (
                      <button data-testid={`ao-remove-${r.codice}`} onClick={() => removeRow(r.codice)} className="rounded p-2 text-red-600 hover:bg-red-50" aria-label={`Rimuovi ${r.descrizione}`} title="Rimuovi dall'ordine"><Trash2 size={16} /></button>
                    ) : (
                      <button data-testid={`ao-add-${r.codice}`} onClick={() => addRow(r.codice, Math.max(1, Number(r.lotto_ordine) || 1))} disabled={!canManuallyAdd(r)} className="rounded p-2 text-emerald-700 hover:bg-emerald-50 disabled:cursor-not-allowed disabled:opacity-30" aria-label={`Aggiungi ${r.descrizione}`} title={canManuallyAdd(r) ? "Aggiungi all'ordine" : r.motivo || "Articolo da verificare"}><Plus size={16} /></button>
                    )}
                  </div>
                  {r.anomalia && r.stato !== "ANOMALIA" ? <Badge tone="error">ANOMALIA STOCK</Badge> : null}
                  <button type="button" className="ao-details-toggle" aria-expanded={expandedCode === r.codice} onClick={() => setExpandedCode(current => current === r.codice ? "" : r.codice)}>Dettagli</button>
                </td>
              </tr>
              {expandedCode === r.codice && <tr className="ao-detail-row"><td colSpan={7}>
                <div className="font-medium text-slate-800">{r.motivo}</div>
                <div>Negozio {formatNum(r.giacenza_negozio ?? 0)} · Vending {formatNum(r.giacenza_vending ?? 0)} · Vendite vending {formatNum(r.venduti_vending ?? 0)} · Vendite {breveGg}gg {formatNum(r.venduto_breve ?? r.venduto_10gg)} · Domanda/giorno {formatNum(r.domanda_gg, 2)}</div>
                <div>Copertura negozio {r.copertura_negozio_gg == null ? "∞" : `${formatNum(r.copertura_negozio_gg)} gg`} · Copertura vending {r.copertura_vending_gg == null ? "∞" : `${formatNum(r.copertura_vending_gg)} gg`}</div>
                <div>Target {formatNum(r.target_scorta)} · Lotto {formatNum(r.lotto_ordine)} · Valore listino {r.totale ? formatEur(r.totale) : "—"}</div>
              </td></tr>}
              </Fragment>
            ))}
            {!loading && !error && righe.length === 0 && <tr><td colSpan={7} className="text-center py-8 text-slate-400">Nessun articolo nella bozza con le categorie selezionate.</td></tr>}
          </tbody>
        </table>
      </Card>
      <ConfirmDialog
        open={confirmOpen}
        title={`Confermare Auto-Order ${orderPolicy === "AUTO_ORDER_3_1" ? "3.1" : "2.0"}?`}
        confirmLabel="Crea ordine fornitore"
        loading={confirming}
        confirmDisabled={(reviewAlerts.length > 0 && !acknowledgeReview) || (excessRows.length > 0 && !acknowledgeExcess) || (data?.data_quality === "DATI_PARZIALI" && (!acknowledgePartial || partialReason.trim().length < 10))}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={conferma}
      >
        <p>Politica selezionata: <b>{orderPolicy === "AUTO_ORDER_3_1" ? "Auto-Order 3.1 (validazione server)" : "Auto-Order 2.0 (fallback)"}</b>. Verranno create <b>{formatNum(allRighe.length)}</b> righe ordine fornitore per un totale di <b>{formatEur(allRighe.reduce((sum, row) => sum + (row.totale || 0), 0))}</b>.</p>
        {reviewAlerts.length > 0 && <div className="mt-3 rounded border border-amber-300 bg-amber-50 p-3 text-sm" data-testid="ao-review-confirmation">
          <p className="font-semibold">Il controllo sviste segnala {reviewAlerts.length} {reviewAlerts.length === 1 ? "articolo" : "articoli"} da verificare:</p>
          <ul className="mt-2 max-h-32 list-disc overflow-y-auto pl-5">{reviewAlerts.map(alert => <li key={alert.codice}>{alert.descrizione} ({alert.codice}): {alert.reasons.join(" ")}</li>)}</ul>
          <label className="mt-3 flex items-start gap-2"><input data-testid="ao-acknowledge-review" type="checkbox" checked={acknowledgeReview} onChange={event => setAcknowledgeReview(event.target.checked)} /> Ho verificato queste segnalazioni e confermo la bozza.</label>
        </div>}
        {excessRows.length > 0 && <div className="mt-3 rounded border border-amber-300 bg-amber-50 p-3 text-sm">
          <p className="font-semibold">Hai aumentato {excessRows.length} quantità rispetto alla proposta 3.1:</p>
          <ul className="mt-2 max-h-32 list-disc overflow-y-auto pl-5">{excessRows.map(row => <li key={row.codice}>{row.descrizione || row.codice}: {row.quantita_3_1_massima || 0} → {row.qta_da_ordinare}</li>)}</ul>
          <label className="mt-3 flex items-start gap-2"><input data-testid="ao-acknowledge-excess" type="checkbox" checked={acknowledgeExcess} onChange={event => setAcknowledgeExcess(event.target.checked)} /> Confermo queste quantità e voglio creare l’ordine fornitore.</label>
        </div>}
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <label className="text-sm">Fornitore <input value={supplierName} onChange={event => setSupplierName(event.target.value)} maxLength={120} placeholder="Nome fornitore (facoltativo)" className="mt-1 w-full rounded border px-2 py-1" /></label>
          <label className="text-sm">Consegna prevista <input type="date" value={expectedDelivery} onChange={event => setExpectedDelivery(event.target.value)} className="mt-1 w-full rounded border px-2 py-1" /></label>
        </div>
        {orderPolicy === "AUTO_ORDER_3_1" && comparison?.delivery_schedule && <p className="mt-2 text-sm text-slate-600">Il calendario propone {receiptDateLabel(comparison.delivery_schedule.delivery_date)}. Se il fornitore anticipa o rinvia la consegna, scegli qui la data comunicata.{expectedDelivery && expectedDelivery !== comparison.delivery_schedule.delivery_date ? " Le quantità proposte restano calcolate sulla data ordinaria." : ""}</p>}
        {data?.data_quality === "DATI_PARZIALI" && <div className="mt-3 rounded border border-amber-300 bg-amber-50 p-3 text-sm">
          <p className="font-semibold">Fonti parziali: verifica i dati prima dell’ordine.</p>
          <label className="mt-2 flex items-center gap-2"><input type="checkbox" checked={acknowledgePartial} onChange={event => setAcknowledgePartial(event.target.checked)} /> Confermo di aver verificato le fonti</label>
          <label className="mt-2 block">Motivo della deroga<input data-testid="ao-partial-reason" value={partialReason} onChange={event => setPartialReason(event.target.value)} maxLength={500} className="mt-1 w-full rounded border px-2 py-1" placeholder="Indica la verifica svolta (almeno 10 caratteri)" /></label>
        </div>}
        <p className="mt-2 text-slate-600">Questa azione non carica il magazzino: le giacenze aumentano solo dalla pagina <b>Carico Merce</b> quando la merce arriva fisicamente.</p>
      </ConfirmDialog>
    </Layout>
  );
}
