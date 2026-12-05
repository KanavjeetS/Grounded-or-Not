import React, { useState } from 'react';

type Closure = {
  snapshot_status: string;
  truncated: boolean;
  evidence: { clause: string; document: string; chars: [number, number]; text: string; roles: string[]; rules: string[] }[];
};

export default function EvidenceExplorer() {
  const [snapshot, setSnapshot] = useState<object | null>(null);
  const [rules, setRules] = useState<object | null>(null);
  const [action, setAction] = useState('');
  const [clause, setClause] = useState('');
  const [result, setResult] = useState<Closure | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function readFile(file: File | undefined, setValue: (value: object | null) => void) {
    setValue(null);
    setResult(null);
    setError('');
    if (!file) return;
    try {
      const parsed: unknown = JSON.parse(await file.text());
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) throw new Error('Choose a JSON object.');
      setValue(parsed);
    } catch {
      setError(`Could not read ${file.name} as a JSON object.`);
    }
  }

  async function inspect(event: React.FormEvent) {
    event.preventDefault();
    if (!snapshot || !rules) return;
    setError('');
    setResult(null);
    setBusy(true);
    try {
      const response = await fetch('/v1/evidence', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot, rules, action: action.trim() || null, clause_ids: clause.trim() ? [clause.trim()] : [] }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'The evidence request is invalid.');
      setResult(body);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to inspect evidence.');
    } finally {
      setBusy(false);
    }
  }

  return <section className="card explorer"><p className="eyebrow">POLICY STUDIO · DRAFT</p><h2>Inspect linked evidence</h2>
    <p className="sub">Load a draft snapshot and proposed rules to see the clauses connected to an action or seed clause.</p>
    <div className="explorer-grid"><form onSubmit={inspect}>
      <label htmlFor="snapshot-file">DRAFT SNAPSHOT JSON</label><input id="snapshot-file" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], setSnapshot)} required />
      <label htmlFor="rules-file">RULES JSON</label><input id="rules-file" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], setRules)} required />
      <label htmlFor="action">POLICY ACTION</label><input id="action" placeholder="e.g. receive_refund" value={action} onChange={event => setAction(event.target.value)} />
      <label htmlFor="clause">SEED CLAUSE ID (OPTIONAL)</label><input id="clause" value={clause} onChange={event => setClause(event.target.value)} />
      <button disabled={!snapshot || !rules || (!action.trim() && !clause.trim()) || busy}>{busy ? 'Inspecting…' : 'Inspect evidence'}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{result ? <><p className="label">{result.evidence.length} LINKED CLAUSES · {result.snapshot_status.toUpperCase()}</p>
      {result.truncated && <p className="error">Some rule links extend beyond the traversal limit.</p>}
      {result.evidence.map(item => <div className="evidence" key={item.clause}><span>{item.document} · {item.roles.join(', ')}</span><blockquote>{item.text}</blockquote><p className="foot">{item.clause}<br/>Characters {item.chars[0]}–{item.chars[1]}{item.rules.length > 0 && <> · {item.rules.join(', ')}</>}</p></div>)}
    </> : <p className="sub">Linked clauses will appear here after inspection.</p>}</div></div>
    <p className="disclaimer">This view follows links in the supplied draft rules. Human review and policy publication are still required.</p>
  </section>;
}
