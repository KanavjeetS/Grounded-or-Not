import Ajv2020 from 'ajv/dist/2020.js';
import schema from '../../../../schemas/report.schema.json';
import type { GroundedVerificationReport } from './report.generated';

const validateReport = new Ajv2020({ allErrors: true, strict: false })
  .compile<GroundedVerificationReport>(schema);

function hasOrderedDurationRanges(value: unknown): boolean {
  if (!value || typeof value !== 'object' || !('claims' in value) || !Array.isArray(value.claims)) return true;
  for (const claim of value.claims) {
    if (!claim || typeof claim !== 'object' || !('slots' in claim) || !claim.slots || typeof claim.slots !== 'object') continue;
    if (!('durations' in claim.slots) || !Array.isArray(claim.slots.durations)) continue;
    for (const duration of claim.slots.durations) {
      if (!duration || typeof duration !== 'object' || !('range' in duration)) continue;
      const range = duration.range;
      if (!Array.isArray(range) || range.length !== 2 ||
          !Number.isInteger(range[0]) || !Number.isInteger(range[1]) || range[0] > range[1]) return false;
    }
  }
  return true;
}

function hasUniqueClaimIDs(value: GroundedVerificationReport): boolean {
  const ids = new Set<string>();
  for (const claim of value.claims) {
    if (ids.has(claim.claim_id)) return false;
    ids.add(claim.claim_id);
  }
  return true;
}

function hasExactCodePointSpans(value: GroundedVerificationReport): string | null {
  const answer = Array.from(value.answer);
  const claimSpans: { start: number; end: number; index: number }[] = [];
  for (const [claimIndex, claim] of value.claims.entries()) {
    const [start, end] = claim.answer_span as [number, number];
    const sourceText = claim.source_text ?? claim.text;
    if (start > end || end > answer.length || answer.slice(start, end).join('') !== sourceText) {
      return `claims[${claimIndex}].answer_span`;
    }
    claimSpans.push({ start, end, index: claimIndex });
    for (const [conditionIndex, conditionSpan] of (claim.condition_spans ?? []).entries()) {
      const [conditionStart, conditionEnd] = conditionSpan as [number, number];
      if (conditionStart > conditionEnd || conditionStart < start || conditionEnd > end ||
          conditionEnd > answer.length || answer.slice(conditionStart, conditionEnd).join('').trim() === '') {
        return `claims[${claimIndex}].condition_spans[${conditionIndex}]`;
      }
    }
    for (const [durationIndex, duration] of (claim.slots?.durations ?? []).entries()) {
      const [durationStart, durationEnd] = duration.span as [number, number];
      if (durationStart > durationEnd || durationStart < start || durationEnd > end ||
          durationEnd > answer.length || answer.slice(durationStart, durationEnd).join('') !== duration.text) {
        return `claims[${claimIndex}].slots.durations[${durationIndex}].span`;
      }
      if (duration.anchor_span) {
        const [anchorStart, anchorEnd] = duration.anchor_span as [number, number];
        if (anchorStart > anchorEnd || anchorStart < start || anchorEnd > end || anchorEnd > answer.length ||
            answer.slice(anchorStart, anchorEnd).join('').toLocaleLowerCase() !== duration.anchor) {
          return `claims[${claimIndex}].slots.durations[${durationIndex}].anchor_span`;
        }
      }
    }
    for (const [markerIndex, marker] of (claim.slots?.markers ?? []).entries()) {
      const [markerStart, markerEnd] = marker.span as [number, number];
      if (markerStart > markerEnd || markerStart < start || markerEnd > end ||
          markerEnd > answer.length || answer.slice(markerStart, markerEnd).join('') !== marker.text) {
        return `claims[${claimIndex}].slots.markers[${markerIndex}].span`;
      }
    }
    for (const [amountIndex, amount] of (claim.slots?.amounts ?? []).entries()) {
      const [amountStart, amountEnd] = amount.span as [number, number];
      if (amountStart > amountEnd || amountStart < start || amountEnd > end ||
          amountEnd > answer.length || answer.slice(amountStart, amountEnd).join('') !== amount.text) {
        return `claims[${claimIndex}].slots.amounts[${amountIndex}].span`;
      }
    }
    for (const [dateIndex, date] of (claim.slots?.dates ?? []).entries()) {
      const [dateStart, dateEnd] = date.span as [number, number];
      if (dateStart > dateEnd || dateStart < start || dateEnd > end ||
          dateEnd > answer.length || answer.slice(dateStart, dateEnd).join('') !== date.text) {
        return `claims[${claimIndex}].slots.dates[${dateIndex}].span`;
      }
    }
    for (const [quantityIndex, quantity] of (claim.slots?.quantities ?? []).entries()) {
      const [quantityStart, quantityEnd] = quantity.span as [number, number];
      if (quantityStart > quantityEnd || quantityStart < start || quantityEnd > end ||
          quantityEnd > answer.length || answer.slice(quantityStart, quantityEnd).join('') !== quantity.text) {
        return `claims[${claimIndex}].slots.quantities[${quantityIndex}].span`;
      }
    }
  }
  claimSpans.sort((left, right) => left.start - right.start || left.end - right.end || left.index - right.index);
  let previousEnd = 0;
  for (const span of claimSpans) {
    if (span.start < previousEnd) return `claims[${span.index}].answer_span`;
    previousEnd = span.end;
  }
  return null;
}

export function parseReport(value: unknown): GroundedVerificationReport {
  if (!validateReport(value)) {
    const issue = validateReport.errors?.[0];
    const location = issue?.instancePath || 'report';
    throw new Error(`The verification service returned an invalid report at ${location}.`);
  }
  if (!hasOrderedDurationRanges(value)) {
    throw new Error('The verification service returned an invalid report at claims.slots.durations.range.');
  }
  if (!hasUniqueClaimIDs(value)) {
    throw new Error('The verification service returned an invalid report at claims.claim_id (duplicate ID).');
  }
  const invalidSpan = hasExactCodePointSpans(value);
  if (invalidSpan) {
    throw new Error(`The verification service returned an invalid report at ${invalidSpan}.`);
  }
  return value;
}
