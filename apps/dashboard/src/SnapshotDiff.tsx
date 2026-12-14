import React, { useRef, useState } from 'react';
import { parseJsonStrict } from './contracts/json';
import { parseImpactReviews } from './contracts/impactReview';
import { apiErrorMessage, apiFetch } from './api';

type Clause = { clause: string; document: string; page?: number; source_path?: number[]; chars: [number, number]; text: string };
type Diff = { documents: { document: string; status: string; before_metadata?: unknown; after_metadata?: unknown }[];
  clauses: { added: Clause[]; removed: Clause[]; retained: { before: Clause; after: Clause }[] };
  rules?: { rule_id: string; status: string; changed_fields: string[]; before: unknown; after: unknown }[];
  claim_bindings?: { binding_id: string; status: string; changed_fields: string[]; before: unknown; after: unknown }[];
  required_facts?: { binding_id: string; fact_id: string; status: string; before: unknown; after: unknown }[];
  ontology?: { variable: string; status: string; changed_fields: string[]; before: unknown; after: unknown }[];
  impact_analysis?: { method: string; review_count: number; potentially_impacted_claims: number; coverage_verified: false;
    truncated_review_count?: number;
    results: { review_index: number; claim_id: string; status: string; changed_clauses: string[]; changed_rules: string[];
      changed_rules_for_action: string[]; changed_bindings?: string[]; changed_required_facts?: string[] }[] } };

export default function SnapshotDiff() {
  const [before, setBefore] = useState<object | null>(null);
  const [after, setAfter] = useState<object | null>(null);
  const [beforeRules, setBeforeRules] = useState<object | null>(null);
  const [afterRules, setAfterRules] = useState<object | null>(null);
  const [impactReviews, setImpactReviews] = useState<object[] | null>(null);
  const [loadSavedReviews, setLoadSavedReviews] = useState(false);
  const [result, setResult] = useState<Diff | null>(null);
  const [busy, setBusy] = useState(false);
  const [retentionBefore, setRetentionBefore] = useState('');
  const [retentionConfirmation, setRetentionConfirmation] = useState('');
  const [retentionBusy, setRetentionBusy] = useState(false);
  const [retentionStatus, setRetentionStatus] = useState('');
  const [holdDigest, setHoldDigest] = useState('');
  const [holdReason, setHoldReason] = useState('');
  const [holds, setHolds] = useState<Array<{ digest: string; reason: string; actor: string; occurred_at: string }>>([]);
  const [holdAudit, setHoldAudit] = useState<Array<{ digest: string; action: 'placed' | 'released'; reason: string; actor: string; occurred_at: string }>>([]);
  const [retentionAudit, setRetentionAudit] = useState<Array<{ digest: string; snapshot_id: string; recorded_at: string; deleted_at: string }>>([]);
  const [holdBusy, setHoldBusy] = useState(false);
  const [holdStatus, setHoldStatus] = useState('');
  const [error, setError] = useState('');
  const beforeRead = useRef(0);
  const afterRead = useRef(0);
  const beforeRulesRead = useRef(0);
  const afterRulesRead = useRef(0);
  const impactRead = useRef(0);
  const requestId = useRef(0);

  async function read(file: File | undefined, setter: (value: object | null) => void, readId: React.MutableRefObject<number>) {
    const current = ++readId.current;
    requestId.current += 1;
    setter(null); setResult(null); setError(''); setBusy(false);
    if (!file) return;
    try {
      const parsed = parseJsonStrict(await file.text());
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) throw new Error();
      if (current === readId.current) setter(parsed);
    } catch (cause) {
      if (current === readId.current) setError(cause instanceof Error ? `${file.name}: ${cause.message}` : `Could not read ${file.name} as a JSON object.`);
    }
  }

  async function compare(event: React.FormEvent) {
    event.preventDefault();
    if (!before || !after) return;
    const current = ++requestId.current;
    setBusy(true); setError(''); setResult(null);
    try {
      let reviews = impactReviews ?? [];
      if (loadSavedReviews) {
        const snapshotId = (before as { snapshot_id?: unknown }).snapshot_id;
        if (typeof snapshotId !== 'string' || snapshotId.length === 0) throw new Error('The before snapshot must include a snapshot_id to load saved reviews.');
        const savedResponse = await apiFetch(`/v1/impact-reviews?snapshot_id=${encodeURIComponent(snapshotId)}`);
        const savedBody: unknown = await savedResponse.json();
        if (!savedResponse.ok) throw new Error(apiErrorMessage(savedBody, 'Could not load saved candidate dependencies.'));
        if (typeof savedBody !== 'object' || savedBody === null || !('reviews' in savedBody) ||
            !Array.isArray(savedBody.reviews) || !('snapshot_id' in savedBody) || savedBody.snapshot_id !== snapshotId ||
            !('count' in savedBody) || savedBody.count !== savedBody.reviews.length || savedBody.reviews.length > 1000) {
          throw new Error('The API returned an invalid saved impact review list.');
        }
        reviews = [...parseImpactReviews(savedBody.reviews), ...reviews];
      }
      if (reviews.length > 1000) throw new Error('The combined saved and uploaded review count exceeds 1000.');
      const response = await apiFetch('/v1/snapshot-diff', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ before, after, before_rules: beforeRules, after_rules: afterRules,
          impact_reviews: reviews.length ? reviews : null }) });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Comparison failed.');
      if (current === requestId.current) setResult(body);
    } catch (cause) {
      if (current === requestId.current) setError(cause instanceof Error ? cause.message : 'Unable to compare snapshots.');
    } finally {
      if (current === requestId.current) setBusy(false);
    }
  }

  async function readImpactReviews(file: File | undefined) {
    const current = ++impactRead.current;
    requestId.current += 1;
    setImpactReviews(null); setResult(null); setError(''); setBusy(false);
    if (!file) return;
    try {
      const parsed = parseJsonStrict(await file.text());
      const reviews = parseImpactReviews(parsed);
      if (current === impactRead.current) setImpactReviews(reviews);
    } catch (cause) {
      if (current === impactRead.current) setError(cause instanceof Error ? `${file.name}: ${cause.message}` : `Could not read ${file.name} as a JSON array.`);
    }
  }

  async function pruneTenantReviews(event: React.FormEvent) {
    event.preventDefault();
    if (!retentionBefore || retentionConfirmation !== 'DELETE') return;
    const cutoffDate = new Date(retentionBefore);
    if (!Number.isFinite(cutoffDate.getTime()) || cutoffDate.getTime() >= Date.now()) {
      setRetentionStatus('Choose a cutoff time in the past.');
      return;
    }
    const cutoff = cutoffDate.toISOString();
    setRetentionBusy(true); setRetentionStatus('');
    try {
      const response = await apiFetch(`/v1/impact-reviews?before=${encodeURIComponent(cutoff)}&limit=10000`, { method: 'DELETE' });
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(body, 'Could not apply retention.'));
      if (typeof body !== 'object' || body === null || !('schema_version' in body) || body.schema_version !== '0.1' ||
          !('cutoff' in body) || typeof body.cutoff !== 'string' || Date.parse(body.cutoff) !== cutoffDate.getTime() ||
          !('deleted' in body) || typeof body.deleted !== 'number' || !Number.isInteger(body.deleted) ||
          body.deleted < 0 || body.deleted > 10000 || !('audit_recorded' in body) ||
          typeof body.audit_recorded !== 'boolean' || body.audit_recorded !== (body.deleted > 0)) {
        throw new Error('The API returned an invalid retention result.');
      }
      setRetentionStatus(body.deleted === 0
        ? 'No eligible records were found; no audit entry was needed.'
        : body.deleted === 10000
          ? 'Removed 10,000 records. Run again to process another bounded page; the deletion audit was recorded.'
          : `Removed ${body.deleted} records. The deletion audit was recorded.`);
      setRetentionConfirmation('');
    } catch (cause) {
      setRetentionStatus(cause instanceof Error ? cause.message : 'Unable to apply retention.');
    } finally {
      setRetentionBusy(false);
    }
  }

  async function refreshHolds() {
    setHoldBusy(true); setHoldStatus('');
    try {
      const response = await apiFetch('/v1/impact-reviews/holds?limit=1000');
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(body, 'Could not load legal holds.'));
      if (typeof body !== 'object' || body === null || !('holds' in body) || !Array.isArray(body.holds) ||
          !('count' in body) || body.count !== body.holds.length || body.holds.length > 1000) {
        throw new Error('The API returned an invalid legal hold list.');
      }
      const parsed = body.holds.map((item: unknown) => {
        if (typeof item !== 'object' || item === null || !('digest' in item) || typeof item.digest !== 'string' ||
            !/^sha256:[0-9a-f]{64}$/.test(item.digest) || !('reason' in item) || typeof item.reason !== 'string' ||
            !('actor' in item) || typeof item.actor !== 'string' || !('occurred_at' in item) || typeof item.occurred_at !== 'string' ||
            !('held' in item) || item.held !== true) throw new Error('The API returned an invalid legal hold.');
        return { digest: item.digest, reason: item.reason, actor: item.actor, occurred_at: item.occurred_at };
      });
      setHolds(parsed);
    } catch (cause) {
      setHoldStatus(cause instanceof Error ? cause.message : 'Unable to load legal holds.');
    } finally { setHoldBusy(false); }
  }

  async function refreshHoldAudit() {
    setHoldBusy(true); setHoldStatus('');
    try {
      const response = await apiFetch('/v1/impact-reviews/holds/audit?limit=1000');
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(body, 'Could not load legal hold history.'));
      if (typeof body !== 'object' || body === null || !('events' in body) || !Array.isArray(body.events) ||
          !('count' in body) || body.count !== body.events.length || body.events.length > 1000) {
        throw new Error('The API returned an invalid legal hold history.');
      }
      const parsed = body.events.map((item: unknown) => {
        if (typeof item !== 'object' || item === null || !('digest' in item) || typeof item.digest !== 'string' ||
            !/^sha256:[0-9a-f]{64}$/.test(item.digest) || !('action' in item) || (item.action !== 'placed' && item.action !== 'released') ||
            !('reason' in item) || typeof item.reason !== 'string' || !('actor' in item) || typeof item.actor !== 'string' ||
            !('occurred_at' in item) || typeof item.occurred_at !== 'string') throw new Error('The API returned an invalid hold audit event.');
        return { digest: item.digest, action: item.action as 'placed' | 'released', reason: item.reason,
          actor: item.actor, occurred_at: item.occurred_at };
      });
      setHoldAudit(parsed);
    } catch (cause) {
      setHoldStatus(cause instanceof Error ? cause.message : 'Unable to load legal hold history.');
    } finally { setHoldBusy(false); }
  }

  async function refreshRetentionAudit() {
    setHoldBusy(true); setHoldStatus('');
    try {
      const response = await apiFetch('/v1/impact-reviews/retention/audit?limit=1000');
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(body, 'Could not load deletion history.'));
      if (typeof body !== 'object' || body === null || !('events' in body) || !Array.isArray(body.events) ||
          !('count' in body) || body.count !== body.events.length || body.events.length > 1000) {
        throw new Error('The API returned an invalid deletion history.');
      }
      const parsed = body.events.map((item: unknown) => {
        if (typeof item !== 'object' || item === null || !('digest' in item) || typeof item.digest !== 'string' ||
            !/^sha256:[0-9a-f]{64}$/.test(item.digest) || !('snapshot_id' in item) || typeof item.snapshot_id !== 'string' ||
            !('recorded_at' in item) || typeof item.recorded_at !== 'string' || !('deleted_at' in item) || typeof item.deleted_at !== 'string') {
          throw new Error('The API returned an invalid deletion audit event.');
        }
        return { digest: item.digest, snapshot_id: item.snapshot_id, recorded_at: item.recorded_at, deleted_at: item.deleted_at };
      });
      setRetentionAudit(parsed);
    } catch (cause) {
      setHoldStatus(cause instanceof Error ? cause.message : 'Unable to load deletion history.');
    } finally { setHoldBusy(false); }
  }

  async function mutateHold(event?: React.FormEvent, release = false) {
    event?.preventDefault();
    if (!/^sha256:[0-9a-f]{64}$/.test(holdDigest) || !holdReason.trim()) return;
    setHoldBusy(true); setHoldStatus('');
    try {
      const response = await apiFetch(release
        ? `/v1/impact-reviews/holds/${encodeURIComponent(holdDigest)}/release`
        : '/v1/impact-reviews/holds', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(release ? { reason: holdReason } : { digest: holdDigest, reason: holdReason }),
      });
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(apiErrorMessage(body, 'Could not update the legal hold.'));
      if (typeof body !== 'object' || body === null || !('digest' in body) || body.digest !== holdDigest ||
          !('held' in body) || body.held !== !release || !('changed' in body) || typeof body.changed !== 'boolean') {
        throw new Error('The API returned an invalid legal hold receipt.');
      }
      setHoldStatus(release ? 'Legal hold released and audited.' : 'Legal hold placed and audited.');
      setHoldReason('');
      await refreshHolds();
    } catch (cause) {
      setHoldStatus(cause instanceof Error ? cause.message : 'Unable to update the legal hold.');
    } finally { setHoldBusy(false); }
  }

  return <section className="card explorer"><p className="eyebrow">POLICY STUDIO · DRAFT</p><h2>Compare snapshots</h2>
    <p className="sub">Compare document identity, source metadata, and extracted paragraph text in two draft snapshots.</p>
    <div className="explorer-grid"><form onSubmit={compare}>
      <label htmlFor="diff-before">BEFORE SNAPSHOT JSON</label><input id="diff-before" type="file" accept=".json,application/json" onChange={event => read(event.target.files?.[0], setBefore, beforeRead)} required />
      <label htmlFor="diff-after">AFTER SNAPSHOT JSON</label><input id="diff-after" type="file" accept=".json,application/json" onChange={event => read(event.target.files?.[0], setAfter, afterRead)} required />
      <label htmlFor="diff-before-rules">BEFORE RULES JSON (OPTIONAL)</label><input id="diff-before-rules" type="file" accept=".json,application/json" onChange={event => read(event.target.files?.[0], setBeforeRules, beforeRulesRead)} />
      <label htmlFor="diff-after-rules">AFTER RULES JSON (OPTIONAL)</label><input id="diff-after-rules" type="file" accept=".json,application/json" onChange={event => read(event.target.files?.[0], setAfterRules, afterRulesRead)} />
      <label htmlFor="diff-impact-reviews">PRIOR SNAPSHOT REVIEWS JSON ARRAY (OPTIONAL)</label><input id="diff-impact-reviews" type="file" accept=".json,application/json" onChange={event => readImpactReviews(event.target.files?.[0])} />
      <label className="checkbox-toggle"><input type="checkbox" checked={loadSavedReviews} onChange={event => setLoadSavedReviews(event.target.checked)} />Load candidate reviews saved for this tenant</label>
      <p className="sub">Saved reviews are tenant scoped and contain candidate dependencies only; coverage remains unverified.</p>
      {Boolean(beforeRules) !== Boolean(afterRules) && <p className="sub">Choose both rule sets to compare rules.</p>}
      <button disabled={!before || !after || Boolean(beforeRules) !== Boolean(afterRules) || busy}>{busy ? 'Comparing…' : 'Compare snapshots'}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </form><div aria-live="polite">{result ? <><p className="label">DOCUMENTS</p>
      {result.documents.map(item => <div key={item.document}><p>{item.document} · {item.status}</p>
        {(item.before_metadata !== undefined || item.after_metadata !== undefined) && <details><summary>{item.document} · source metadata</summary>
          <pre>{JSON.stringify({ before: item.before_metadata ?? null, after: item.after_metadata ?? null }, null, 2)}</pre></details>}
      </div>)}
      <p className="label">{result.clauses.added.length} ADDED · {result.clauses.removed.length} REMOVED · {result.clauses.retained.length} RETAINED</p>
      {(['added', 'removed'] as const).flatMap(kind => result.clauses[kind].map(clause => <div className="evidence" key={`${kind}-${clause.clause}`}><span>{kind} · {clause.document}{clause.page != null && ` · page ${clause.page}`}{clause.source_path && ` · structural path ${clause.source_path.join('/')}`} · characters {clause.chars[0]}–{clause.chars[1]}</span><blockquote>{clause.text}</blockquote></div>))}
      {result.rules && <><p className="label">RULE CHANGES</p>{result.rules.map(rule => <details key={rule.rule_id}><summary>{rule.rule_id} · {rule.status}{rule.changed_fields.length > 0 && ` · ${rule.changed_fields.join(', ')}`}</summary><pre>{JSON.stringify({ before: rule.before, after: rule.after }, null, 2)}</pre></details>)}</>}
      {result.claim_bindings && <><p className="label">CLAIM PHRASE BINDING CHANGES</p>{result.claim_bindings.map(binding => <details key={binding.binding_id}><summary>{binding.binding_id} · {binding.status}{binding.changed_fields.length > 0 && ` · ${binding.changed_fields.join(', ')}`}</summary><pre>{JSON.stringify({ before: binding.before, after: binding.after }, null, 2)}</pre></details>)}</>}
      {result.required_facts && result.required_facts.length > 0 && <><p className="label">REQUIRED FACT CHANGES</p>{result.required_facts.map(fact => <details key={`${fact.binding_id}-${fact.fact_id}`}><summary>{fact.fact_id} · {fact.status} · {fact.binding_id}</summary><pre>{JSON.stringify({ before: fact.before, after: fact.after }, null, 2)}</pre></details>)}</>}
      {result.ontology && <><p className="label">ONTOLOGY CHANGES</p>{result.ontology.map(item => <details key={item.variable}><summary>{item.variable} · {item.status}{item.changed_fields.length > 0 && ` · ${item.changed_fields.join(', ')}`}</summary><pre>{JSON.stringify({ before: item.before, after: item.after }, null, 2)}</pre></details>)}</>}
      {result.impact_analysis && <section className="evidence"><span>CANDIDATE DRIFT IMPACT · NOT A COMPLETE SAFETY CHECK</span><p>{result.impact_analysis.potentially_impacted_claims} candidate dependency matches across {result.impact_analysis.review_count} supplied reviews.</p>{(result.impact_analysis.truncated_review_count ?? 0) > 0 && <p className="sub">{result.impact_analysis.truncated_review_count} signed-policy review file(s) contain only the first 25 diagnostics. Impact results are incomplete.</p>}{result.impact_analysis.results.map(item => <p className="sub" key={`${item.review_index}-${item.claim_id}`}>Review {item.review_index + 1} · {item.claim_id}{item.changed_clauses.length > 0 && ` · clauses: ${item.changed_clauses.join(', ')}`}{item.changed_rules.length > 0 && ` · rules: ${item.changed_rules.join(', ')}`}{item.changed_rules_for_action.length > 0 && ` · same-action rules: ${item.changed_rules_for_action.join(', ')}`}{item.changed_bindings?.length ? ` · phrase bindings: ${item.changed_bindings.join(', ')}` : ''}{item.changed_required_facts?.length ? ` · required facts: ${item.changed_required_facts.join(', ')}` : ''}</p>)}<p className="sub">Dependency coverage remains unverified. No match does not establish that a review is unaffected.</p></section>}
    </> : <p className="sub">Document and clause changes will appear here.</p>}</div></div>
    <form className="evidence" onSubmit={pruneTenantReviews}>
      <span>TENANT RETENTION</span>
      <p>Remove candidate dependency records from this tenant's store when recorded on or before the selected time. Each deletion writes an append-only database audit event; removed payloads cannot be restored.</p>
      <label htmlFor="impact-retention-before">DELETE RECORDS RECORDED BEFORE (LOCAL TIME)</label>
      <input id="impact-retention-before" type="datetime-local" value={retentionBefore}
        onChange={event => setRetentionBefore(event.target.value)} required />
      <label htmlFor="impact-retention-confirm">TYPE DELETE TO CONFIRM</label>
      <input id="impact-retention-confirm" value={retentionConfirmation}
        onChange={event => setRetentionConfirmation(event.target.value)} autoComplete="off" required />
      <button type="submit" disabled={retentionBusy || !retentionBefore || retentionConfirmation !== 'DELETE'}>
        {retentionBusy ? 'Applying retention…' : 'Delete old candidate records'}
      </button>
      {retentionStatus && <p aria-live="polite" role="status">{retentionStatus}</p>}
      <p className="sub">Requires tenant credentials with <code>policy:prepare</code>. Each request removes at most 10,000 records. Audit events remain in the database; configure protected backups and external audit export separately.</p>
    </form>
    <section className="evidence" aria-labelledby="impact-holds-title">
      <span id="impact-holds-title">TENANT LEGAL HOLDS</span>
      <p>Place a hold to exclude a candidate dependency record from manual and scheduled retention. Placement and release record the authenticated credential ID and reason in an append only audit log.</p>
      <form onSubmit={event => mutateHold(event)}>
        <label htmlFor="impact-hold-digest">REVIEW SHA-256 DIGEST</label>
        <input id="impact-hold-digest" value={holdDigest} onChange={event => setHoldDigest(event.target.value)} pattern="sha256:[0-9a-f]{64}" required />
        <label htmlFor="impact-hold-reason">REASON</label>
        <input id="impact-hold-reason" value={holdReason} onChange={event => setHoldReason(event.target.value)} maxLength={500} required />
        <button type="submit" disabled={holdBusy || !/^sha256:[0-9a-f]{64}$/.test(holdDigest) || !holdReason.trim()}>Place legal hold</button>
        <button type="button" disabled={holdBusy || !/^sha256:[0-9a-f]{64}$/.test(holdDigest) || !holdReason.trim()} onClick={() => void mutateHold(undefined, true)}>Release legal hold</button>
      </form>
      <button type="button" disabled={holdBusy} onClick={() => void refreshHolds()}>{holdBusy ? 'Loading…' : 'Refresh active holds'}</button>
      <button type="button" disabled={holdBusy} onClick={() => void refreshHoldAudit()}>{holdBusy ? 'Loading…' : 'Load hold audit history'}</button>
      <button type="button" disabled={holdBusy} onClick={() => void refreshRetentionAudit()}>{holdBusy ? 'Loading…' : 'Load deletion audit history'}</button>
      {holdStatus && <p aria-live="polite" role="status">{holdStatus}</p>}
      {holds.map(hold => <details key={hold.digest}><summary>{hold.digest} · {hold.actor}</summary><p>{hold.reason}</p><p className="sub">Placed {hold.occurred_at}</p></details>)}
      {holdAudit.map((event, index) => <details key={`${event.digest}-${event.occurred_at}-${index}`}><summary>{event.action} · {event.digest} · {event.actor}</summary><p>{event.reason}</p><p className="sub">{event.occurred_at}</p></details>)}
      {retentionAudit.map((event, index) => <details key={`${event.digest}-${event.deleted_at}-${index}`}><summary>deleted · {event.digest} · {event.snapshot_id}</summary><p className="sub">Recorded {event.recorded_at}; deleted {event.deleted_at}</p></details>)}
      <p className="sub">Requires tenant credentials with <code>policy:retention</code>.</p>
    </section>
    <p className="disclaimer">Edited text appears as an addition and a removal. Candidate impact checks compare captured clause, rule, and signed phrase binding dependencies; coverage and semantic equivalence remain unverified.</p>
  </section>;
}
