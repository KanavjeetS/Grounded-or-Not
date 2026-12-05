import React from 'react';
import { createRoot } from 'react-dom/client';
import report from '../../../packages/core/grounded/sample_report.json';
import './style.css';

function App() {
  const claim = report.claims[0];
  return <main><header><div className="brand"><span className="mark">G</span> Grounded <span className="muted">or Not</span></div><span className="sample">SAMPLE REPORT</span></header>
    <section className="intro"><p className="eyebrow">VERIFICATION WORKSPACE</p><h1>Evidence you can follow.</h1><p>Explore how a customer support answer compares with its governing policy.</p></section>
    <div className="layout"><section className="card"><div className="cardhead"><div><p className="eyebrow">ANSWER REVIEW</p><h2>Clearance item refund</h2></div><span className="badge">Policy violation</span></div><p className="label">CUSTOMER QUESTION</p><p>Can I return my clearance jacket for a refund?</p><p className="label">ASSISTANT ANSWER</p><div className="answer">{report.answer}</div><div className="claim"><span className="dot"/><div><strong>Contradicted</strong><p>The claim conflicts with the clearance exception.</p></div></div></section>
    <aside className="card"><p className="eyebrow">EVIDENCE</p><h2>Why this was flagged</h2><p className="sub">The governing policy excludes clearance items from refunds.</p><div className="evidence"><span>REFUNDS POLICY · §4.3</span><blockquote>{claim.evidence[0].text}</blockquote></div><p className="label">RULE TRACE</p><ol><li>Refund eligibility rule considered</li><li>Clearance exception applies</li><li>Claim contradicts the policy</li></ol><p className="foot">Example data · {report.provenance.snapshot}</p></aside></div><p className="disclaimer">This is a fixed example report. Live verification is under development.</p></main>;
}

createRoot(document.getElementById('root')!).render(<App />);
