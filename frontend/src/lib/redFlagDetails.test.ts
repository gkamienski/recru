import { describe, expect, it } from 'vitest';

import { extractRedFlagDetails, redFlagSeverity } from './redFlagDetails';

describe('extractRedFlagDetails', () => {
  it('returns nothing for an empty rationale', () => {
    expect(extractRedFlagDetails(null)).toEqual([]);
    expect(extractRedFlagDetails('')).toEqual([]);
  });

  it('picks the red-flag sentence and its follow-ups up to the next dimension', () => {
    const rationale =
      'Skill match (30%): strong Python. Red flags (5%): the listing asks for unpaid overtime. ' +
      'It also mentions a trial period without pay. Contract type (10%): B2B as preferred.';

    expect(extractRedFlagDetails(rationale)).toEqual([
      'Red flags (5%): the listing asks for unpaid overtime.',
      'It also mentions a trial period without pay.',
    ]);
  });

  it('handles bulleted, line-separated rationales and snake_case names', () => {
    const rationale = '- salary_fit: fine\n- red_flags: vague salary "competitive"\n- overall: ok';

    expect(extractRedFlagDetails(rationale)).toEqual(['red_flags: vague salary "competitive"']);
  });

  it('returns nothing when the rationale never mentions red flags', () => {
    expect(extractRedFlagDetails('Skill match: great. Salary fit: good.')).toEqual([]);
  });
});

describe('redFlagSeverity', () => {
  it.each([
    [5, 'low'],
    [33, 'low'],
    [34, 'medium'],
    [66, 'medium'],
    [67, 'high'],
    [100, 'high'],
  ] as const)('maps %i%% to %s', (percent, severity) => {
    expect(redFlagSeverity(percent)).toBe(severity);
  });
});
