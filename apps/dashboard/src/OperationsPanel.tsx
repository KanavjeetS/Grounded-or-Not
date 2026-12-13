import type { ReactElement } from 'react';

export type ServiceReadiness = {
  status: 'ready' | 'unready' | 'unavailable';
  service?: string;
  pipeline_version?: string;
  production_ready: boolean;
  verification?: { mode?: string; automatic_verdicts?: boolean; reason?: string };
  checks?: Record<string, { status: string; reason?: string }>;
  optional_integrations?: Record<string, string>;
};

type OperationsPanelProps = {
  readiness: ServiceReadiness | null;
  refreshing: boolean;
  onRefresh: () => void;
};

function displayName(value: string): string {
  return value.replaceAll('_', ' ').replace(/\b\w/g, letter => letter.toUpperCase());
}

export default function OperationsPanel({ readiness, refreshing, onRefresh }: OperationsPanelProps): ReactElement {
  const runtimeReady = readiness?.status === 'ready';
  return <section className="operations-panel" aria-labelledby="operations-heading">
    <div className="operations-header">
      <div><p className="eyebrow">OPERATIONS</p><h2 id="operations-heading">Service readiness</h2></div>
      <button type="button" className="operations-refresh" onClick={onRefresh} disabled={refreshing}>
        {refreshing ? 'Refreshing…' : 'Refresh status'}
      </button>
    </div>
    {!readiness ? <p role="status">Connecting to the API readiness endpoint…</p> : <>
      <div className="operations-summary" aria-live="polite">
        <div><span>Runtime</span><strong className={runtimeReady ? 'operation-good' : 'operation-warn'}>
          {runtimeReady ? 'Ready' : readiness.status === 'unavailable' ? 'Unavailable' : 'Unready'}
        </strong></div>
        <div><span>Production qualification</span><strong className={readiness.production_ready ? 'operation-good' : 'operation-warn'}>
          {readiness.production_ready ? 'Qualified' : 'Not qualified'}
        </strong></div>
        {readiness.pipeline_version && <div><span>Pipeline</span><strong>{readiness.pipeline_version}</strong></div>}
      </div>
      {readiness.verification?.reason && <p className="operations-limitation">{readiness.verification.reason}</p>}
      {readiness.checks && Object.keys(readiness.checks).length > 0 && <div className="operations-section">
        <h3>Required checks</h3>
        <ul>{Object.entries(readiness.checks).map(([name, check]) => <li key={name}>
          <span>{displayName(name)}</span><strong className={check.status === 'ready' ? 'operation-good' : 'operation-warn'}>{displayName(check.status)}</strong>
          {check.reason && <p>{check.reason}</p>}
        </li>)}</ul>
      </div>}
      {readiness.optional_integrations && Object.keys(readiness.optional_integrations).length > 0 && <details className="operations-section">
        <summary>Optional integrations</summary>
        <ul>{Object.entries(readiness.optional_integrations).map(([name, status]) => <li key={name}>
          <span>{displayName(name)}</span><strong>{displayName(status)}</strong>
        </li>)}</ul>
      </details>}
      {!readiness.production_ready && <p className="operations-disclaimer">Runtime readiness confirms the API can respond. It does not indicate that verification quality or production release gates have passed.</p>}
    </>}
  </section>;
}
