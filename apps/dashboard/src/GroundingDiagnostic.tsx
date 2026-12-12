import React, { useState } from 'react';
import { apiFetch } from './api';

type SupportResult = { score: number; model: string; revision: string; best_chunk?: number; chunks?: { chars: [number, number]; score: number }[] };
type EnsembleResult = { support: SupportResult; nli: { model: string; revision: string; scores: Record<string, number> } };

export default function GroundingDiagnostic({ policy, answer }: { policy: string; answer: string }) {
  const [evidence, setEvidence] = useState('');
  const [claim, setClaim] = useState('');
  const [chunked, setChunked] = useState(false);
  const [includeNli, setIncludeNli] = useState(false);
  const [result, setResult] = useState<SupportResult | EnsembleResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function score(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true); setError(''); setResult(null);
    try {
      const response = await apiFetch(includeNli ? '/v1/ensemble-diagnostic' : '/v1/grounding-diagnostic', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ evidence, claim, chunked }) });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Unable to score this pair.');
      setResult(body);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to reach the local grounding service.');
    } finally {
      setBusy(false);
    }
  }

  const support = result && ('support' in result ? result.support : result);
  const nli = result && 'nli' in result ? result.nli : null;

  return <section className="card explorer"><p className="eyebrow">EXPERIMENTAL · LOCAL MODEL</p><h2>Inspect a support score</h2>
    <p className="sub">Select an evidence passage and a claim. FactCG estimates support for that pair; it does not determine whether the passage is complete or the answer is correct.</p>
    <div className="explorer-grid"><form onSubmit={score}>
      <button type="button" disabled={busy} onClick={() => { setEvidence(policy); setClaim(answer); setResult(null); setError(''); }}>Use playground text</button>
      <label htmlFor="grounding-evidence">SELECTED EVIDENCE</label><textarea id="grounding-evidence" value={evidence} disabled={busy} onChange={event => { setEvidence(event.target.value); setResult(null); }} rows={5} required />
      <label htmlFor="grounding-claim">CLAIM</label><textarea id="grounding-claim" value={claim} disabled={busy} onChange={event => { setClaim(event.target.value); setResult(null); }} rows={3} required />
      <label className="checkbox-toggle"><input type="checkbox" checked={chunked} disabled={busy} onChange={event => { setChunked(event.target.checked); setResult(null); }} /> Score long evidence in chunks</label>
      <label className="checkbox-toggle"><input type="checkbox" checked={includeNli} disabled={busy} onChange={event => { setIncludeNli(event.target.checked); setResult(null); }} /> Include three-way NLI scores</label>
      <button disabled={busy || !evidence.trim() || !claim.trim()}>{busy ? 'Scoring locally…' : 'Score support'}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{support ? <><p className="label">UNCALIBRATED SUPPORT SCORE</p><h3>{support.score.toFixed(4)}</h3><p className="sub">Model: {support.model}<br/>Revision: {support.revision}</p><p className="sub">These scores have no approved decision thresholds and do not change the verification report.</p>{support.chunks && <><p className="sub">The highest chunk score is shown above. A single chunk may omit important context; character offsets are Unicode code points.</p><ol>{support.chunks.map((item, index) => <li key={`${item.chars[0]}-${item.chars[1]}`}>Characters {item.chars[0]}–{item.chars[1]} · {item.score.toFixed(4)}{index === support.best_chunk ? ' · highest' : ''}</li>)}</ol></>}{nli && <><p className="label">UNCALIBRATED NLI SCORES</p>{Object.entries(nli.scores).map(([label, score]) => <p key={label}>{label}: {score.toFixed(4)}</p>)}<p className="sub">Model: {nli.model}<br/>Revision: {nli.revision}</p></>}</> : <p className="sub">Local model scores will appear here after the models are configured.</p>}</div></div>
    <p className="disclaimer">Inputs stay on the local API. The model is loaded only when explicitly configured and may take time to start.</p>
  </section>;
}
