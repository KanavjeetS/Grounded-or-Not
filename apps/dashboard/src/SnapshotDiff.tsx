import React, { useRef, useState } from 'react';

type Clause = { clause: string; document: string; chars: [number, number]; text: string };
type Diff = { documents: { document: string; status: string }[];
  clauses: { added: Clause[]; removed: Clause[]; retained: { before: Clause; after: Clause }[] } };

export default function SnapshotDiff() {
  const [before, setBefore] = useState<object | null>(null);
  const [after, setAfter] = useState<object | null>(null);
  const [result, setResult] = useState<Diff | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const beforeRead = useRef(0);
  const afterRead = useRef(0);
  const requestId = useRef(0);

  async function read(file: File | undefined, setter: (value: object | null) => void, readId: React.MutableRefObject<number>) {
    const current = ++readId.current;
    requestId.current += 1;
    setter(null); setResult(null); setError(''); setBusy(false);
    if (!file) return;
    try {
      const parsed: unknown = JSON.parse(await file.text());
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) throw new Error();
      if (current === readId.current) setter(parsed);
    } catch {
      if (current === readId.current) setError(`Could not read ${file.name} as a JSON object.`);
    }
  }

  async function compare(event: React.FormEvent) {
    event.preventDefault();
    if (!before || !after) return;
    const current = ++requestId.current;
    setBusy(true); setError(''); setResult(null);
    try {
      const response = await fetch('/v1/snapshot-diff', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ before, after }) });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Comparison failed.');
      if (current === requestId.current) setResult(body);
    } catch (cause) {
      if (current === requestId.current) setError(cause instanceof Error ? cause.message : 'Unable to compare snapshots.');
    } finally {
      if (current === requestId.current) setBusy(false);
    }
  }

  return <section className="card explorer"><p className="eyebrow">POLICY STUDIO · DRAFT</p><h2>Compare snapshots</h2>
    <p className="sub">Compare exact document and paragraph text in two plain-text draft snapshots.</p>
    <div className="explorer-grid"><form onSubmit={compare}>
      <label htmlFor="diff-before">BEFORE SNAPSHOT JSON</label><input id="diff-before" type="file" accept=".json,application/json" onChange={event => read(event.target.files?.[0], setBefore, beforeRead)} required />
      <label htmlFor="diff-after">AFTER SNAPSHOT JSON</label><input id="diff-after" type="file" accept=".json,application/json" onChange={event => read(event.target.files?.[0], setAfter, afterRead)} required />
      <button disabled={!before || !after || busy}>{busy ? 'Comparing…' : 'Compare snapshots'}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{result ? <><p className="label">DOCUMENTS</p>
      {result.documents.map(item => <p key={item.document}>{item.document} · {item.status}</p>)}
      <p className="label">{result.clauses.added.length} ADDED · {result.clauses.removed.length} REMOVED · {result.clauses.retained.length} RETAINED</p>
      {(['added', 'removed'] as const).flatMap(kind => result.clauses[kind].map(clause => <div className="evidence" key={`${kind}-${clause.clause}`}><span>{kind} · {clause.document} · characters {clause.chars[0]}–{clause.chars[1]}</span><blockquote>{clause.text}</blockquote></div>))}
    </> : <p className="sub">Document and clause changes will appear here.</p>}</div></div>
    <p className="disclaimer">Edited text appears as an addition and a removal. Semantic equivalence and downstream impact have not been assessed.</p>
  </section>;
}
