import type { ChangeEvent } from 'react';

import type { AppliedView, OfferListFilters } from '../api/offers';
import { SENIORITY_LEVELS } from '../constants';
import { useKnownSources } from '../hooks/useKnownSources';
import { boolToSelectValue, selectValueToBool } from '../lib/triStateBoolean';

interface OfferFiltersProps {
  filters: OfferListFilters;
  onChange: (next: OfferListFilters) => void;
}

export function OfferFilters({ filters, onChange }: OfferFiltersProps) {
  const { sources: knownSources } = useKnownSources();

  const handleSourceChange = (event: ChangeEvent<HTMLSelectElement>) => {
    const value = event.target.value;
    onChange({ ...filters, source: value === '' ? undefined : value });
  };

  const handleRemoteChange = (event: ChangeEvent<HTMLSelectElement>) => {
    onChange({ ...filters, remote: selectValueToBool(event.target.value) });
  };

  const handleSeniorityChange = (event: ChangeEvent<HTMLSelectElement>) => {
    const value = event.target.value;
    onChange({ ...filters, seniority: value === '' ? undefined : value });
  };

  const handleMinSalaryChange = (event: ChangeEvent<HTMLInputElement>) => {
    const raw = event.target.value;
    if (raw === '') {
      onChange({ ...filters, minSalary: undefined });
      return;
    }
    const parsed = Math.max(0, Number(raw));
    onChange({ ...filters, minSalary: parsed });
  };

  const handleAppliedViewChange = (event: ChangeEvent<HTMLSelectElement>) => {
    onChange({ ...filters, appliedView: event.target.value as AppliedView });
  };

  const handleShowHiddenChange = (event: ChangeEvent<HTMLInputElement>) => {
    onChange({ ...filters, showHidden: event.target.checked });
  };

  const handleShowExpiredChange = (event: ChangeEvent<HTMLInputElement>) => {
    onChange({ ...filters, showExpired: event.target.checked });
  };

  return (
    <div className="flex flex-wrap items-end gap-4">
      <label className="flex flex-col gap-1 text-sm text-[var(--color-text-muted)]">
        Source
        <select className="input" value={filters.source ?? ''} onChange={handleSourceChange}>
          <option value="">All sources</option>
          {knownSources.map((source) => (
            <option key={source.id} value={source.id}>
              {source.label}
            </option>
          ))}
        </select>
      </label>

      <label className="flex flex-col gap-1 text-sm text-[var(--color-text-muted)]">
        Remote
        <select
          className="input"
          value={boolToSelectValue(filters.remote)}
          onChange={handleRemoteChange}
        >
          <option value="">Any</option>
          <option value="true">Remote</option>
          <option value="false">On-site</option>
        </select>
      </label>

      <label className="flex flex-col gap-1 text-sm text-[var(--color-text-muted)]">
        Seniority
        <select className="input" value={filters.seniority ?? ''} onChange={handleSeniorityChange}>
          <option value="">Any</option>
          {SENIORITY_LEVELS.map((level) => (
            <option key={level} value={level}>
              {level}
            </option>
          ))}
        </select>
      </label>

      <label className="flex flex-col gap-1 text-sm text-[var(--color-text-muted)]">
        Min net salary (PLN)
        <input
          className="input"
          type="number"
          min={0}
          placeholder="take-home, e.g. 12000"
          title="Estimated monthly take-home pay: UoP after ZUS, health and PIT; B2B on 12% lump-sum tax with full ZUS"
          value={filters.minSalary ?? ''}
          onChange={handleMinSalaryChange}
        />
      </label>

      <label
        className="flex flex-col gap-1 text-sm text-[var(--color-text-muted)]"
        title="Offers you marked applied (or the same job posted elsewhere) stay out of the list for 30 days, then come back as fresh"
      >
        Applied
        <select
          className="input"
          value={filters.appliedView ?? 'fresh'}
          onChange={handleAppliedViewChange}
        >
          <option value="fresh">Hide applied (last 30 days)</option>
          <option value="applied">Applied only</option>
          <option value="all">All offers</option>
        </select>
      </label>

      <div className="flex flex-col gap-1 text-sm text-[var(--color-text-muted)]">
        <span>Visibility</span>
        <label className="input flex items-center gap-2 text-[var(--color-text)]">
          <input
            type="checkbox"
            className="h-4 w-4 accent-[var(--color-accent)]"
            checked={filters.showHidden ?? false}
            onChange={handleShowHiddenChange}
          />
          Show hidden offers
        </label>
        <label className="input flex items-center gap-2 text-[var(--color-text)]">
          <input
            type="checkbox"
            className="h-4 w-4 accent-[var(--color-accent)]"
            checked={filters.showExpired ?? false}
            onChange={handleShowExpiredChange}
          />
          Show expired offers
        </label>
      </div>
    </div>
  );
}
