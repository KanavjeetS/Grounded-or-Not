import React, { useRef, useState } from 'react';
import { parseJsonStrict } from './contracts/json';

type JsonObject = Record<string, unknown>;
type PreparedApproval = { bundle_hash: string; message_base64: string };
type Publication = JsonObject & { publication_hash: string; bundle_hash: string };

function asObject(value: unknown): JsonObject {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error('Expected a JSON object.');
  return value as JsonObject;
}

export default function PolicyPublication() {
  const [snapshot, setSnapshot] = useState<JsonObject | null>(null);
  const [rules, setRules] = useState<JsonObject | null>(null);
  const [approvals, setApprovals] = useState<JsonObject | null>(null);
  const [keyring, setKeyring] = useState<JsonObject | null>(null);
  const [asOf, setAsOf] = useState('');
  const [prepared, setPrepared] = useState<PreparedApproval | null>(null);
  const [publication, setPublication] = useState<Publication | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const readIds = useRef(new Map<string, number>());

  async function readFile(file: File | undefined, field: string, setter: (value: JsonObject | null) => void, changesBundle = false) {
    const current = (readIds.current.get(field) ?? 0) + 1;
    readIds.current.set(field, current);
    if (changesBundle) { setPrepared(null); setApprovals(null); setKeyring(null); }
    setPublication(null); setStatus(''); setError('');
    setter(null);
    if (!file) return;
    try {
      const value = asObject(parseJsonStrict(await file.text()));
      if (current === readIds.current.get(field)) setter(value);
    } catch (cause) {
      if (current === readIds.current.get(field)) setError(cause instanceof Error ? `${file.name}: ${cause.message}` : `Could not read ${file.name}.`);
    }
  }

  async function request(path: string, body: JsonObject) {
    const response = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const result: unknown = await response.json();
    if (!response.ok) {
      const detail = typeof result === 'object' && result !== null && 'detail' in result && typeof result.detail === 'string'
        ? result.detail : `Request failed (${response.status}).`;
      throw new Error(detail);
    }
    return asObject(result);
  }

  async function prepare(event: React.FormEvent) {
    event.preventDefault();
    if (!snapshot || !rules) return;
    setBusy(true); setError(''); setStatus(''); setPrepared(null); setPublication(null);
    try {
      const result = await request('/v1/approval-message', { snapshot, rules, ...(asOf ? { as_of: asOf } : {}) });
      setPrepared(result as PreparedApproval);
      setStatus('Canonical approval message prepared. Have each authorized reviewer sign these bytes using external key management.');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to prepare the approval message.');
    } finally {
      setBusy(false);
    }
  }

  async function publish(event: React.FormEvent) {
    event.preventDefault();
    if (!snapshot || !rules || !approvals || !keyring) return;
    setBusy(true); setError(''); setStatus(''); setPublication(null);
    try {
      const artifact = await request('/v1/policy-publication', { snapshot, rules, approvals, keyring, ...(asOf ? { as_of: asOf } : {}) }) as Publication;
      const verified = await request('/v1/policy-publication/verify', { publication: artifact, keyring });
      if (verified.valid !== true || verified.publication_hash !== artifact.publication_hash) {
        throw new Error('The API returned a publication that did not pass independent verification.');
      }
      setPublication(artifact);
      setStatus(`Publication verified for reviewers ${(verified.reviewers as string[]).join(', ')}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Unable to create and verify the publication.');
    } finally {
      setBusy(false);
    }
  }

  function download() {
    if (!publication) return;
    const url = URL.createObjectURL(new Blob([`${JSON.stringify(publication, null, 2)}\n`], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url; link.download = `policy-publication-${publication.bundle_hash.slice(7, 19)}.json`;
    link.click(); window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  return <section className="card explorer policy-publication">
    <p className="eyebrow">POLICY STUDIO · APPROVAL</p><h2>Prepare and verify publication</h2>
    <p className="sub">Use externally managed reviewer keys. This workspace prepares the canonical message, checks reviewer signatures, and downloads a verified artifact. It does not deploy policy or store reviewer keys.</p>
    <div className="explorer-grid"><div>
      <form onSubmit={prepare}>
        <label htmlFor="publication-snapshot">DRAFT SNAPSHOT JSON</label>
        <input id="publication-snapshot" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], 'snapshot', setSnapshot, true)} />
        <label htmlFor="publication-rules">RULES JSON</label>
        <input id="publication-rules" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], 'rules', setRules, true)} />
        <label htmlFor="publication-as-of">POLICY EFFECTIVE DATE (OPTIONAL)</label>
        <input id="publication-as-of" type="date" value={asOf} onChange={event => {
          setAsOf(event.target.value); setPrepared(null); setApprovals(null); setKeyring(null); setPublication(null); setStatus(''); setError('');
        }} />
        <button disabled={!snapshot || !rules || busy}>{busy ? 'Preparing…' : 'Prepare reviewer message'}</button>
      </form>
      {prepared && <div className="evidence" aria-live="polite"><span>SHA-256 POLICY BUNDLE · {prepared.bundle_hash}</span>
        <label htmlFor="approval-message">BASE64 MESSAGE FOR EXTERNAL SIGNING</label>
        <textarea id="approval-message" readOnly value={prepared.message_base64} rows={4} onFocus={event => event.currentTarget.select()} />
        <p className="sub">Sign the decoded message bytes with each reviewer’s authorized external tool. Do not provide private keys here.</p>
      </div>}
      {prepared && <form onSubmit={publish}>
        <label htmlFor="publication-approvals">REVIEWER SIGNATURES JSON</label>
        <input id="publication-approvals" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], 'approvals', setApprovals)} />
        <label htmlFor="publication-keyring">TRUSTED PUBLIC KEYRING JSON</label>
        <input id="publication-keyring" type="file" accept=".json,application/json" onChange={event => readFile(event.target.files?.[0], 'keyring', setKeyring)} />
        <button disabled={!approvals || !keyring || busy}>{busy ? 'Verifying…' : 'Verify and create publication'}</button>
      </form>}
      {error && <p className="error" role="alert">{error}</p>}
      {status && <p className="sub" role="status">{status}</p>}
      {publication && <div className="evidence"><span>VERIFIED PUBLICATION · {publication.publication_hash}</span><p>Bundle {publication.bundle_hash}</p><button type="button" onClick={download}>Download publication JSON</button></div>}
    </div><div>
      <p className="label">REVIEWER WORKFLOW</p>
      <ol><li>Load a draft snapshot and its rules.</li><li>Prepare the canonical approval message and send the bytes to each authorized reviewer’s signing tool.</li><li>Load the approval signatures and trusted public-key registry.</li><li>Verify all signatures and download the immutable publication envelope.</li></ol>
      <p className="sub">All signers must be listed in every rule’s <code>review.by</code>. The keyring is trusted only because you supplied it; this prototype does not authenticate key ownership or manage rotation and revocation.</p>
    </div></div>
  </section>;
}
