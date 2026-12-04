export default function LocalAIProposal({ proposal, busy, onConfirm, onDismiss }) {
  if (!proposal) return null;
  return (
    <section className="mt-4 rounded-lg border-2 border-amber-400 bg-amber-50 p-4" aria-label="Anteprima operazione AI">
      <p className="text-xs font-bold uppercase tracking-wide text-amber-900">Anteprima · nessuna modifica applicata</p>
      <h3 className="mt-1 text-lg font-bold text-slate-900">{proposal.title}</h3>
      <p className="mt-1 text-sm text-slate-700">{proposal.description}</p>
      <dl className="mt-3 space-y-1 text-sm">
        {proposal.changes?.map(change => (
          <div key={change.label} className="flex justify-between gap-3 border-b border-amber-200 py-1">
            <dt>{change.label}</dt>
            <dd className="font-semibold">{change.before} → {change.after}</dd>
          </div>
        ))}
      </dl>
      {proposal.columns?.length ? <div className="mt-3 text-xs text-slate-700">
        Colonne vending: {proposal.columns.map(row => `${row.column}: ${row.before} → ${row.after}`).join(" · ")}
      </div> : null}
      <p className="mt-3 text-xs text-slate-600">La proposta scade dopo 10 minuti. Prima di applicarla il gestionale ricontrolla i valori correnti.</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" disabled={busy} onClick={onConfirm} className="rounded-lg bg-[#173d59] px-4 py-2 font-semibold text-white disabled:opacity-40">{proposal.confirm_label || "Conferma e applica"}</button>
        <button type="button" disabled={busy} onClick={onDismiss} className="rounded-lg border border-slate-300 px-4 py-2 font-semibold text-slate-700 disabled:opacity-40">Non applicare</button>
      </div>
    </section>
  );
}
