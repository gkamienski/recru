import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import * as offerScoreApi from '../api/offerScore';
import { RedFlagBadge } from './RedFlagBadge';

vi.mock('../api/offerScore', () => ({
  fetchOfferScore: vi.fn(),
}));

const fetchOfferScoreMock = vi.mocked(offerScoreApi.fetchOfferScore);

function makeScore(rationale: string | null): offerScoreApi.MatchScoreResponse {
  return {
    id: 1,
    offer_id: 7,
    profile_id: 1,
    engine: 'langchain',
    score_percent: 60,
    dimensions: { red_flags: 0.4 },
    rationale,
    created_at: '2026-01-01T00:00:00Z',
  };
}

beforeEach(() => {
  fetchOfferScoreMock.mockReset();
});

describe('RedFlagBadge', () => {
  it('shows the percent and severity on the chip', () => {
    render(<RedFlagBadge offerId={7} redFlagsPercent={40} />);

    const badge = screen.getByRole('button', { name: /red flags 40%/i });
    expect(badge).toHaveTextContent('40%');
    expect(badge.className).toContain('red-flag-medium');
    expect(fetchOfferScoreMock).not.toHaveBeenCalled();
  });

  it('opens a tooltip with the red-flag sentences on hover, fetching once', async () => {
    fetchOfferScoreMock.mockResolvedValue(
      makeScore(
        'Skill match: strong. Red flags: the ad asks for unpaid overtime. Contract type: fine.',
      ),
    );
    render(<RedFlagBadge offerId={7} redFlagsPercent={40} />);
    const badge = screen.getByRole('button', { name: /red flags 40%/i });

    await userEvent.hover(badge);

    const tooltip = await screen.findByRole('tooltip');
    expect(tooltip).toHaveTextContent('Medium · 40%');
    await waitFor(() =>
      expect(tooltip).toHaveTextContent('Red flags: the ad asks for unpaid overtime.'),
    );
    expect(tooltip).not.toHaveTextContent('Skill match');
    expect(fetchOfferScoreMock).toHaveBeenCalledWith(7);

    await userEvent.unhover(badge);
    await waitFor(() => expect(screen.queryByRole('tooltip')).not.toBeInTheDocument());
    await userEvent.hover(badge);
    await screen.findByRole('tooltip');
    expect(fetchOfferScoreMock).toHaveBeenCalledTimes(1);
  });

  it('falls back to the whole rationale when no sentence names red flags', async () => {
    fetchOfferScoreMock.mockResolvedValue(makeScore('Listing looks like a body-leasing agency.'));
    render(<RedFlagBadge offerId={7} redFlagsPercent={80} />);

    await userEvent.hover(screen.getByRole('button', { name: /red flags 80%/i }));

    const tooltip = await screen.findByRole('tooltip');
    await waitFor(() =>
      expect(tooltip).toHaveTextContent('did not describe this red flag separately'),
    );
    expect(tooltip).toHaveTextContent('Listing looks like a body-leasing agency.');
    expect(tooltip).toHaveTextContent('High · 80%');
  });

  it('closes on Escape', async () => {
    fetchOfferScoreMock.mockResolvedValue(makeScore('Red flags: none really.'));
    render(<RedFlagBadge offerId={7} redFlagsPercent={10} />);

    await userEvent.click(screen.getByRole('button', { name: /red flags 10%/i }));
    expect(await screen.findByRole('tooltip')).toBeInTheDocument();

    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('tooltip')).not.toBeInTheDocument());
  });
});
