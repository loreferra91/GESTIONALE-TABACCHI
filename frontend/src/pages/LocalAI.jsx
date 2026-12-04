import { useEffect, useState } from "react";
import Layout from "../components/Layout";
import { api, apiErrorMessage } from "../lib/api";
import LocalAIProposal from "../components/LocalAIProposal";

const LOCAL = typeof window !== "undefined" && window.location.hostname === "127.0.0.1" && window.location.port === "18085";
const OLLAMA_DOWNLOAD = /Windows/i.test(navigator.userAgent)
  ? "https://ollama.com/download/windows"
  : "https://ollama.com/download/mac";

export default function LocalAI() {
  const [status, setStatus] = useState(null);
  const [error, setError] = useState("");
  const [question, setQuestion] = useState("");
  const [selectedModel, setSelectedModel] = useState("");
  const [answer, setAnswer] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!LOCAL) return undefined;
    let active = true;
    const refresh = async () => {
      try {
        const response = await api.get("/local-ai/status");
        if (active) setStatus(response.data);
      } catch (err) {
        if (active) setError(apiErrorMessage(err, "Stato Ollama non disponibile"));
      }
    };
    refresh();
    const timer = setInterval(refresh, 2500);
    return () => { active = false; clearInterval(timer); };
  }, []);

  const downloadModel = async () => {
    setError("");
    try {
      await api.post("/local-ai/setup");
      const response = await api.get("/local-ai/status");
      setStatus(response.data);
    } catch (err) {
      setError(apiErrorMessage(err, "Impossibile scaricare il modello"));
    }
  };

  const installOllama = async () => {
    setError("");
    try {
      await api.post("/local-ai/install");
      const response = await api.get("/local-ai/status");
      setStatus(response.data);
    } catch (err) {
      setError(apiErrorMessage(err, "Impossibile avviare l'installazione di Ollama"));
    }
  };

  const ask = async event => {
    event.preventDefault();
    if (!question.trim() || busy) return;
    setBusy(true);
    setError("");
    setAnswer(null);
    try {
      const model = selectedModel || (status.model_ready ? status.model : status.models[0]);
      const response = await api.post("/local-ai/ask", { question: question.trim(), model, context: "/assistente-locale" }, { timeout: 300000 });
      setAnswer(response.data);
    } catch (err) {
      setError(apiErrorMessage(err, "Il modello locale non ha risposto"));
    } finally {
      setBusy(false);
    }
  };

  const confirmProposal = async () => {
    if (!answer?.proposal || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.post(`/local-ai/proposals/${answer.proposal.id}/confirm`, { confirm: true });
      setAnswer({ answer: answer.proposal.type === "order_draft" ? "Ordine creato nella copia offline. Verificalo in Auto-Order prima di inviarlo al fornitore." : "Operazione applicata alla copia offline e registrata dal gestionale.", sources: answer.sources || [] });
    } catch (err) {
      setError(apiErrorMessage(err, "La proposta non è stata applicata"));
      setAnswer(null);
    } finally {
      setBusy(false);
    }
  };

  const auditInventory = async () => {
    if (busy) return;
    setBusy(true);
    setError("");
    setAnswer(null);
    try {
      const response = await api.get("/local-ai/inventory-audit", { timeout: 45000 });
      setAnswer(response.data);
    } catch (err) {
      setError(apiErrorMessage(err, "Controllo giacenze non riuscito"));
    } finally {
      setBusy(false);
    }
  };

  const progress = status?.download;
  const percent = progress?.total ? Math.min(100, Math.round(100 * progress.completed / progress.total)) : null;
  const installer = status?.installer;
  const installerPercent = installer?.total ? Math.min(100, Math.round(100 * installer.completed / installer.total)) : null;

  return (
    <Layout title="Assistente locale" subtitle="Ollama" statusMode="hidden">
      <div className="mx-auto max-w-4xl space-y-6 p-4 md:p-8">
        <div>
          <p className="text-sm font-bold uppercase tracking-wider text-amber-700">Solo sulla copia offline</p>
          <h1 className="mt-1 text-3xl font-bold text-slate-900">Assistente locale</h1>
          <p className="mt-2 text-slate-600">Consulta i dati del gestionale con Ollama su questo computer. Rettifiche delle giacenze, soglie e ordini Auto-Order locali richiedono un’anteprima e la tua conferma; il controllo giacenze usa verifiche dirette del database.</p>
        </div>

        {!LOCAL ? <div className="rounded-lg border border-amber-300 bg-amber-50 p-5">Apri questa funzione dalla copia desktop offline.</div> : (
          <>
            <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm" aria-label="Configurazione Ollama">
              <h2 className="text-xl font-semibold">Configurazione iniziale</h2>
              {!status?.ollama_running ? (
                <div className="mt-3 space-y-3 text-slate-700">
                  <p>Scarica l’installer ufficiale di Ollama, poi completa i passaggi mostrati dal sistema. Il download richiede circa 235 MB su Mac o 2 GB su Windows.</p>
                  {installer?.state === "downloading" ? <p role="status">Scaricamento installer Ollama in corso{installerPercent !== null ? ` · ${installerPercent}%` : ""}</p>
                    : <button type="button" className="rounded-lg bg-slate-900 px-4 py-2 font-semibold text-white" onClick={installOllama}>Installa Ollama</button>}
                  {installer?.state === "opened" ? <p role="status">Installer aperto. Completa l’installazione, avvia Ollama e torna qui.</p> : null}
                  {installer?.state === "error" ? <p role="alert" className="text-red-700">{installer.error}</p> : null}
                  <p className="text-sm">Se preferisci, puoi <a className="underline" href={OLLAMA_DOWNLOAD} target="_blank" rel="noopener noreferrer">scaricarlo direttamente dal sito ufficiale</a>. Il collegamento viene rilevato automaticamente.</p>
                </div>
              ) : status?.models?.length ? (
                <div className="mt-3 space-y-3">
                  <p className="font-semibold text-emerald-700">Ollama ha {status.models.length} modelli locali disponibili. Puoi lavorare senza Internet.</p>
                  {!status.model_ready ? <button type="button" className="rounded-lg bg-slate-900 px-4 py-2 font-semibold text-white" onClick={downloadModel}>Scarica il modello consigliato {status.model}</button> : null}
                </div>
              ) : (
                <div className="mt-3 space-y-3">
                  <p>Ollama è avviato. Scarica una volta il modello {status?.model} (circa 2,5 GB).</p>
                  {progress?.state === "downloading" ? (
                    <div role="status" className="text-slate-700">{progress.status || "Scaricamento in corso"}{percent !== null ? ` · ${percent}%` : ""}</div>
                  ) : <button type="button" className="rounded-lg bg-slate-900 px-4 py-2 font-semibold text-white" onClick={downloadModel}>Scarica il modello locale</button>}
                  {progress?.state === "error" ? <p role="alert" className="text-red-700">{progress.error}</p> : null}
                </div>
              )}
            </section>

            <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
              <h2 className="text-xl font-semibold">Interroga il gestionale</h2>
              <p className="mt-2 text-sm text-slate-600">L’assistente può leggere le collezioni del backup: prodotti, vendite, ordini, vending, contabilità e storico. Le risposte AI possono sbagliare: verifica i numeri prima di usarli per decisioni operative.</p>
              <button type="button" disabled={busy} onClick={auditInventory} className="mt-4 rounded-lg border border-[#173d59] px-4 py-2 font-semibold text-[#173d59] disabled:opacity-40">Controlla giacenze prodotti e vending</button>
              <form onSubmit={ask} className="mt-4 space-y-3">
                {status?.models?.length ? <div>
                  <label htmlFor="local-ai-model" className="mb-1 block font-semibold">Modello locale</label>
                  <select id="local-ai-model" className="w-full rounded-lg border border-slate-300 p-2" value={selectedModel || (status.model_ready ? status.model : status.models[0])} onChange={event => setSelectedModel(event.target.value)}>
                    {status.models.map(model => <option key={model} value={model}>{model}</option>)}
                  </select>
                  {status.loaded_models?.includes(selectedModel || (status.model_ready ? status.model : status.models[0])) ? <p className="mt-1 text-xs text-emerald-700">Modello già caricato in memoria</p> : null}
                </div> : null}
                <label htmlFor="local-ai-question" className="block font-semibold">La tua domanda</label>
                <textarea id="local-ai-question" className="min-h-28 w-full rounded-lg border border-slate-300 p-3" maxLength={1200} value={question} onChange={event => setQuestion(event.target.value)} placeholder="Per esempio: quanti prodotti hanno giacenza negozio pari a zero?" />
                <button type="submit" disabled={!status?.models?.length || busy || !question.trim()} className="rounded-lg bg-[#173d59] px-5 py-2 font-semibold text-white disabled:cursor-not-allowed disabled:opacity-40">{busy ? "Sto consultando i dati…" : "Chiedi all’assistente"}</button>
              </form>
              {error ? <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-red-800">{error}</p> : null}
              {answer ? <div className="mt-5 rounded-lg bg-slate-50 p-4" role="status">
                <h3 className="font-semibold">{answer.audit ? "Verifica giacenze" : "Risposta"}</h3>
                <p className="mt-2 whitespace-pre-wrap text-slate-800">{answer.answer}</p>
                <p className="mt-3 text-xs text-slate-500">Letture: {answer.sources?.length ? answer.sources.map(source => `${source.collection} (${source.operation})`).join(", ") : "nessuna"}.</p>
                <LocalAIProposal proposal={answer.proposal} busy={busy} onConfirm={confirmProposal} onDismiss={() => setAnswer(null)} />
              </div> : null}
            </section>
          </>
        )}
      </div>
    </Layout>
  );
}
