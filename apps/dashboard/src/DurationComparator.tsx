import React, { useState } from 'react';
import { parseJsonStrict } from './contracts/json';
import { apiFetch } from './api';

type Result = { status: string; reason?: string; differences?: string[]; counterexample?: { value: number; unit: string; anchor: string } | null };
const initial = { variable: 'days_since_delivery', value: 14, unit: 'calendar_day', comparator: '<=', anchor: 'delivery' };

export default function DurationComparator() {
  const [claim, setClaim] = useState(JSON.stringify({ ...initial, value: 30 }, null, 2));
  const [policy, setPolicy] = useState(JSON.stringify(initial, null, 2));
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function compare(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true); setError(''); setResult(null);
    try {
      const response = await apiFetch('/v1/duration-comparison', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ claim: parseJsonStrict(claim), policy: parseJsonStrict(policy) }) });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Invalid duration comparison.');
      setResult(body);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to compare durations.');
    } finally {
      setBusy(false);
    }
  }

  return <section className="card explorer"><p className="eyebrow">STRUCTURED SLOT DIAGNOSTIC</p><h2>Compare duration predicates</h2>
    <p className="sub">Enter two predicates for the same policy variable. Values are nonnegative whole days.</p>
    <div className="explorer-grid"><form onSubmit={compare}>
      <label htmlFor="duration-claim">CLAIM PREDICATE JSON</label><textarea id="duration-claim" value={claim} disabled={busy} onChange={event => { setClaim(event.target.value); setResult(null); }} rows={7} />
      <label htmlFor="duration-policy">POLICY PREDICATE JSON</label><textarea id="duration-policy" value={policy} disabled={busy} onChange={event => { setPolicy(event.target.value); setResult(null); }} rows={7} />
      <button disabled={busy}>{busy ? 'Comparing…' : 'Compare durations'}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{result ? <><p className="label">PREDICATE RELATION</p><h3>{result.status.toLowerCase().replaceAll('_', ' ')}</h3>
      {result.reason && <p className="sub">{result.reason}</p>}{result.differences && <p className="sub">Different fields: {result.differences.join(', ')}</p>}
      {result.counterexample && <p className="sub">Counterexample: {result.counterexample.value} {result.counterexample.unit.replaceAll('_', ' ')} from {result.counterexample.anchor}.</p>}</> : <p className="sub">The relation and any counterexample will appear here.</p>}</div></div>
    <p className="disclaimer">The inputs and their binding to policy text are supplied by the caller. This comparison does not assign a claim verdict.</p>
  </section>;
}
