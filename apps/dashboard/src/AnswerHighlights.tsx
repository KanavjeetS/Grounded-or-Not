import type { ReactNode } from 'react';
import type { GroundedVerificationReport } from './contracts/report.generated';
import './answer-highlights.css';

function label(value: string): string {
  return value.toLowerCase().replaceAll('_', ' ');
}

export default function AnswerHighlights({ report }: { report: GroundedVerificationReport }) {
  const answer = Array.from(report.answer);
  const claims: { claim: GroundedVerificationReport['claims'][number]; index: number; start: number; end: number }[] = [];
  for (const [index, claim] of report.claims.entries()) {
    const [start, end] = claim.answer_span;
    if (typeof start === 'number' && typeof end === 'number' && Number.isInteger(start) &&
        Number.isInteger(end) && start >= 0 && end > start && end <= answer.length) {
      claims.push({ claim, index, start, end });
    }
  }
  claims.sort((left, right) => left.start - right.start || left.end - right.end || left.index - right.index);

  let cursor = 0;
  const parts: ReactNode[] = [];
  for (const { claim, index, start, end } of claims) {
    const visibleStart = Math.max(start, cursor);
    if (visibleStart > cursor) parts.push(answer.slice(cursor, visibleStart).join(''));
    if (visibleStart < end) {
      parts.push(
        <mark
          key={`${claim.claim_id}-${index}`}
          className={`answer-highlight answer-highlight--${claim.verdict.toLowerCase()}`}
          title={`Claim ${claim.claim_id}: ${label(claim.verdict)}`}
        >
          {answer.slice(visibleStart, end).join('')}
        </mark>,
      );
      cursor = end;
    }
  }
  if (cursor < answer.length) parts.push(answer.slice(cursor).join(''));

  const verdicts = [...new Set(report.claims.map(claim => claim.verdict))];
  return <>
    <div className="answer" aria-label="Answer with claim spans highlighted">{parts}</div>
    {verdicts.length > 0 && <ul className="answer-legend" aria-label="Claim highlight legend">
      {verdicts.map(verdict => <li key={verdict}>
        <span className={`answer-swatch answer-swatch--${verdict.toLowerCase()}`} aria-hidden="true" />
        {label(verdict)}
      </li>)}
    </ul>}
  </>;
}
