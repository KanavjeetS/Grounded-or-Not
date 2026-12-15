import { test, expect } from '@playwright/test';
import { createContractAjv } from '../src/contracts/ajv';

test('enforces RFC 3339 date-time values in the shared request schema', () => {
  const validate = createContractAjv().compile({ type: 'string', format: 'date-time' });
  expect(validate('2024-02-29T10:15:30Z')).toBe(true);
  expect(validate('2024-02-29T10:15:30.123456+05:30')).toBe(true);
  for (const value of [
    '0000-02-29T10:15:30Z', '2025-02-29T10:15:30Z', '2024-13-01T10:15:30Z', '2024-02-29T24:00:00Z',
    '2024-02-29T10:61:30Z', '2024-02-29T10:15:60Z', '2024-02-29T10:15:30',
    '2024-02-29T10:15:30+25:00', '2024-02-29T10:15:30.1234567Z',
  ]) {
    expect(validate(value)).toBe(false);
  }
});
