import React, { useCallback, useEffect, useRef, useState } from 'react';
import { apiErrorMessage, apiFetch } from './api';

type Batch = {
  batch_id: string; status: string; total: number; succeeded: number; failed: number;
  pending: number; running: number; cancel_requested: boolean; created_at: string;
  webhook_delivery?: {
    status: 'pending' | 'delivered'; attempts: number; delivered_at: string | null;
    next_attempt_at: string; last_error_code: string | null;
  } | null;
};
type BatchItem = { ordinal: number; status: string; report: Record<string, unknown> | null; error_code: string | null };

async function responseJson(response: Response): Promise<Record<string, unknown>> {
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) throw new Error(apiErrorMessage(body, `Batch request failed (${response.status}).`));
  if (typeof body !== 'object' || body === null || Array.isArray(body)) throw new Error('The batch service returned an invalid response.');
  return body as Record<string, unknown>;
}

async function supportsIdempotency(): Promise<boolean> {
  const identity = await responseJson(await apiFetch('/v1/auth/identity'));
  if (typeof identity.idempotency_enabled !== 'boolean') throw new Error('The API returned an invalid idempotency capability.');
  return identity.idempotency_enabled;
}

export default function BatchPanel() {
  const [batches, setBatches] = useState<Batch[]>([]);
  const [selected, setSelected] = useState('');
  const [items, setItems] = useState<BatchItem[]>([]);
  const [itemsOffset, setItemsOffset] = useState(0);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const fileInput = useRef<HTMLInputElement | null>(null);
  const uploadKey = useRef<string | null>(null);
  const mutationKeys = useRef(new Map<string, string>());

  const refresh = useCallback(async () => {
    const body = await responseJson(await apiFetch('/v1/batches?limit=50'));
    if (!Array.isArray(body.items)) throw new Error('The batch service returned an invalid queue.');
    setBatches(body.items as Batch[]);
  }, []);

  useEffect(() => {
    let active = true;
    const update = async () => {
      try { await refresh(); }
      catch (cause) {
        if (active) {
          setError('');
          setNotice(cause instanceof Error ? cause.message : 'Batch queue is unavailable.');
        }
      }
    };
    void update();
    const timer = window.setInterval(() => { void update(); }, 2500);
    return () => { active = false; window.clearInterval(timer); };
  }, [refresh]);

  useEffect(() => {
    if (!selected) { setItems([]); return; }
    let active = true;
    const load = async () => {
      try {
        const body = await responseJson(await apiFetch(`/v1/batches/${encodeURIComponent(selected)}/items?limit=10&offset=${itemsOffset}`));
        if (active && Array.isArray(body.items)) setItems(body.items as BatchItem[]);
      } catch (cause) {
        if (active) setNotice(cause instanceof Error ? cause.message : 'Batch results are unavailable.');
      }
    };
    void load();
    const timer = window.setInterval(() => { void load(); }, 3000);
    return () => { active = false; window.clearInterval(timer); };
  }, [selected, itemsOffset]);

  async function upload(event: React.FormEvent) {
    event.preventDefault();
    if (!file) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const headers = new Headers();
      if (await supportsIdempotency()) {
        uploadKey.current ??= crypto.randomUUID();
        headers.set('Idempotency-Key', uploadKey.current);
      }
      const form = new FormData(); form.append('file', file);
      const batch = await responseJson(await apiFetch('/v1/batches', { method: 'POST', body: form, headers })) as unknown as Batch;
      setSelected(batch.batch_id); setItemsOffset(0); setFile(null); if (fileInput.current) fileInput.current.value = ''; uploadKey.current = null; setNotice(`Queued ${batch.total} verification requests.`);
      await refresh();
    } catch (cause) { setError(cause instanceof Error ? cause.message : 'Unable to submit this batch.'); }
    finally { setBusy(false); }
  }

  async function mutate(batchId: string, action: 'cancel' | 'delete') {
    setError(''); setNotice('');
    try {
      const headers = new Headers();
      if (await supportsIdempotency()) {
        const key = `${action}:${batchId}`;
        let requestKey = mutationKeys.current.get(key);
        if (!requestKey) {
          requestKey = crypto.randomUUID();
          mutationKeys.current.set(key, requestKey);
        }
        headers.set('Idempotency-Key', requestKey);
      }
      const response = await apiFetch(`/v1/batches/${encodeURIComponent(batchId)}${action === 'cancel' ? '/cancel' : ''}`, { method: action === 'cancel' ? 'POST' : 'DELETE', headers });
      if (action === 'cancel') await responseJson(response);
      else if (!response.ok) await responseJson(response);
      mutationKeys.current.delete(`${action}:${batchId}`);
      if (selected === batchId && action === 'delete') { setSelected(''); setItems([]); }
      setNotice(action === 'cancel' ? 'Cancellation requested.' : 'Batch deleted from the active store.');
      await refresh();
    } catch (cause) { setError(cause instanceof Error ? cause.message : `Unable to ${action} this batch.`); }
  }

  return <section className="card batch-panel" aria-labelledby="batch-title">
    <div className="cardhead"><div><p className="eyebrow">BATCH VERIFICATION</p><h2 id="batch-title">Review JSONL files</h2></div><span className="badge">{batches.length} retained</span></div>
    <p className="sub">Upload up to 500 standard verification requests as `.jsonl` or `.ndjson`. Each line uses the same request fields as the single answer checker.</p>
    <form className="batch-upload" onSubmit={upload}>
      <label htmlFor="batch-file">JSON Lines file</label><input ref={fileInput} id="batch-file" type="file" accept=".jsonl,.ndjson,application/json" onChange={event => { uploadKey.current = null; setFile(event.target.files?.[0] ?? null); }} />
      <button disabled={busy || !file}>{busy ? 'Submitting…' : 'Submit batch'}</button>
    </form>
    {notice && <p className="gate-pass" role="status">{notice}</p>}{error && <p className="error" role="alert">{error}</p>}
    <div className="case-table"><table><thead><tr><th>Batch</th><th>Status</th><th>Progress</th><th>Webhook</th><th>Created</th><th>Actions</th></tr></thead><tbody>
      {batches.map(batch => <tr key={batch.batch_id}><td><button type="button" className="batch-link" onClick={() => { setSelected(batch.batch_id); setItemsOffset(0); }}>{batch.batch_id.slice(0, 12)}</button></td><td>{batch.cancel_requested ? 'cancelling' : batch.status.replaceAll('_', ' ')}</td><td>{batch.succeeded + batch.failed}/{batch.total} · {batch.running} running</td><td>{!batch.webhook_delivery ? 'Not configured' : batch.webhook_delivery.status === 'delivered' ? 'Delivered' : batch.webhook_delivery.attempts === 0 ? 'Pending' : `Retry ${batch.webhook_delivery.attempts} · ${batch.webhook_delivery.last_error_code ?? 'waiting'}`}</td><td>{new Date(batch.created_at).toLocaleString()}</td><td>{(batch.status === 'queued' || batch.status === 'running') && <button type="button" className="batch-action" onClick={() => void mutate(batch.batch_id, 'cancel')}>Cancel</button>}{!['queued', 'running'].includes(batch.status) && <button type="button" className="batch-action" onClick={() => void mutate(batch.batch_id, 'delete')}>Delete</button>}</td></tr>)}
      {batches.length === 0 && <tr><td colSpan={6}>No batches have been submitted.</td></tr>}
    </tbody></table></div>
    {selected && <div className="batch-results"><p className="eyebrow">RESULTS · {selected}</p><p className="sub">Showing {items.length ? `${itemsOffset + 1}–${itemsOffset + items.length}` : '0'} of {batches.find(batch => batch.batch_id === selected)?.total ?? 0} requests.</p>{items.map(item => <details key={item.ordinal}><summary>Request {item.ordinal} · {item.status}{item.error_code ? ` · ${item.error_code}` : ''}</summary>{item.report && <pre>{JSON.stringify(item.report, null, 2)}</pre>}</details>)}<div className="batch-pagination"><button type="button" className="batch-action" disabled={itemsOffset === 0} onClick={() => setItemsOffset(Math.max(0, itemsOffset - 10))}>Previous 10</button><button type="button" className="batch-action" disabled={itemsOffset + 10 >= (batches.find(batch => batch.batch_id === selected)?.total ?? 0)} onClick={() => setItemsOffset(itemsOffset + 10)}>Next 10</button></div></div>}
    <p className="sub">Requests and reports remain tenant scoped and expire according to the configured batch retention period.</p>
  </section>;
}
