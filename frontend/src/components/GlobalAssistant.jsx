import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Robot, X } from "@phosphor-icons/react";
import { api, apiErrorMessage } from "../lib/api";
import LocalAIProposal from "./LocalAIProposal";

const LOCAL = typeof window !== "undefined" && window.location.hostname === "127.0.0.1" && window.location.port === "18085";
const session = { open: false, question: "", answer: null, model: "" };

export default function GlobalAssistant({ section }) {
  const location = useLocation();
  const navigate = useNavigate();
  const [open, setOpen] = useState(session.open);
  const [status, setStatus] = useState(null);
  const [question, setQuestion] = useState(session.question);
  const [answer, setAnswer] = useState(session.answer);
  const [model, setModel] = useState(session.model);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!LOCAL) return undefined;
    let active = true;
    api.get("/local-ai/status").then(response => {
      if (active) setStatus(response.data);
    }).catch(() => {});
    return () => { active = false; };
  }, []);

  if (!LOCAL || !status) return null;

  const ask = async event => {
    event.preventDefault();
    if (!question.trim() || busy || !status.models?.length) return;
    setBusy(true);
    setError("");
    setAnswer(null);
    session.question = question;
    session.answer = null;
    try {
      const selectedModel = model || (status.model_ready ? status.model : status.models[0]);
      const response = await api.post("/local-ai/ask", {
        question: question.trim(), model: selectedModel, context: location.pathname,
      }, { timeout: 300000 });
      setAnswer(response.data);
      session.answer = response.data;
      api.get("/local-ai/status").then(result => setStatus(result.data)).catch(() => {});
    } catch (err) {
      setError(apiErrorMessage(err, "L'assistente locale non ha risposto"));
    } finally {
      setBusy(false);
    }
  };

  const confirm = async () => {
    if (!answer?.proposal || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.post(`/local-ai/proposals/${answer.proposal.id}/confirm`, { confirm: true });
      const applied = { answer: answer.proposal.type === "order_draft" ? "Ordine creato nella copia offline. Verificalo in Auto-Order prima di inviarlo al fornitore." : "Operazione applicata alla copia offline e registrata dal gestionale.", sources: answer.sources || [] };
      setAnswer(applied);
      session.answer = applied;
    } catch (err) {
      setError(apiErrorMessage(err, "La proposta non è stata applicata"));
      setAnswer(null);
      session.answer = null;
    } finally {
      setBusy(false);
    }
  };

  return <>
    <button type="button" onClick={() => setOpen(value => { session.open = !value; return !value; })} aria-label="Apri assistente AI globale" aria-expanded={open} className="fixed bottom-5 right-5 z-40 flex items-center gap-2 rounded-full bg-[#173d59] px-5 py-3 font-semibold text-white shadow-xl">
      <Robot size={22} weight="fill" /> AI locale
    </button>
    {open ? <section role="dialog" aria-label="Assistente AI globale" className="fixed bottom-20 right-3 z-50 flex max-h-[75vh] w-[min(420px,calc(100vw-24px))] flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl md:right-5">
      <div className="flex items-center justify-between border-b border-slate-200 p-4">
        <div><h2 className="font-bold">Assistente AI locale</h2><p className="text-xs text-slate-600">Disponibile in tutte le sezioni · dati su questo computer</p></div>
        <button type="button" onClick={() => { session.open = false; setOpen(false); }} aria-label="Chiudi assistente"><X size={20} /></button>
      </div>
      <div className="overflow-y-auto p-4">
        <p className="mb-3 text-xs text-slate-600">Sezione: {section || "Gestionale"}. L’assistente legge tutto il backup locale. Può preparare rettifiche giacenze, soglie e ordini Auto-Order locali, da applicare solo dopo la tua conferma.</p>
        {!status.models?.length ? <p className="text-sm">Installa e avvia Ollama dalla pagina Assistente locale. <button type="button" className="font-semibold underline" onClick={() => { session.open = false; setOpen(false); navigate("/assistente-locale"); }}>Apri configurazione</button></p> : <form onSubmit={ask} className="space-y-2">
          <label htmlFor="global-ai-model" className="block text-sm font-semibold">Modello sul computer</label>
          <select id="global-ai-model" value={model || (status.model_ready ? status.model : status.models[0])} onChange={event => { setModel(event.target.value); session.model = event.target.value; }} className="w-full rounded-lg border border-slate-300 p-2 text-sm">
            {status.models.map(name => <option key={name} value={name}>{name}</option>)}
          </select>
          {status.loaded_models?.includes(model || (status.model_ready ? status.model : status.models[0])) ? <p className="text-xs text-emerald-700">Modello già caricato in memoria</p> : null}
          <label htmlFor="global-ai-question" className="block text-sm font-semibold">Cosa vuoi fare?</label>
          <textarea id="global-ai-question" value={question} onChange={event => { session.question = event.target.value; setQuestion(event.target.value); }} maxLength={1200} className="min-h-24 w-full rounded-lg border border-slate-300 p-2 text-sm" placeholder="Chiedi un’analisi o proponi una modifica con codice e quantità esatti" />
          <button type="submit" disabled={busy || !question.trim()} className="rounded-lg bg-[#173d59] px-4 py-2 font-semibold text-white disabled:opacity-40">{busy ? "Sto lavorando…" : "Invia"}</button>
        </form>}
        {error ? <p role="alert" className="mt-3 rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</p> : null}
        {answer ? <div role="status" className="mt-4 rounded-lg bg-slate-50 p-3 text-sm">
          <p className="whitespace-pre-wrap">{answer.answer}</p>
          {answer.sources?.length ? <p className="mt-2 text-xs text-slate-500">Letture: {answer.sources.map(source => source.collection).join(", ")}</p> : null}
          <LocalAIProposal proposal={answer.proposal} busy={busy} onConfirm={confirm} onDismiss={() => { setAnswer(null); session.answer = null; }} />
        </div> : null}
      </div>
    </section> : null}
  </>;
}
