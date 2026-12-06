import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type RefObject,
} from 'react';
import { createPortal } from 'react-dom';

import { fetchOfferScore, type MatchScoreResponse } from '../api/offerScore';
import {
  extractRedFlagDetails,
  redFlagSeverity,
  type RedFlagSeverity,
} from '../lib/redFlagDetails';

interface RedFlagBadgeProps {
  offerId: number;
  redFlagsPercent: number;
}

const OPEN_DELAY_MS = 120;
const CLOSE_DELAY_MS = 150;
const POPOVER_WIDTH = 340;
const VIEWPORT_MARGIN = 8;

const SEVERITY_LABEL = { low: 'Low', medium: 'Medium', high: 'High' } as const;

type LoadState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'loaded'; score: MatchScoreResponse | null }
  | { status: 'error' };

interface Position {
  top: number;
  left: number;
  placement: 'below' | 'above';
}

// A red "flag" chip shown next to an offer's title when its latest match score found a red
// flag. Hovering (or focusing) it opens a popover with the red-flag part of the matcher's
// rationale, fetched once on first open. The popover is portalled to <body> with fixed
// positioning, so the table's scroll container does not clip it.
export function RedFlagBadge({ offerId, redFlagsPercent }: RedFlagBadgeProps) {
  const [open, setOpen] = useState(false);
  const [load, setLoad] = useState<LoadState>({ status: 'idle' });
  const [position, setPosition] = useState<Position | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const timerRef = useRef<number | null>(null);
  const popoverId = useId();
  const severity = redFlagSeverity(redFlagsPercent);

  const clearTimer = () => {
    if (timerRef.current != null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  };

  const scheduleOpen = () => {
    clearTimer();
    timerRef.current = window.setTimeout(() => setOpen(true), OPEN_DELAY_MS);
  };

  const scheduleClose = () => {
    clearTimer();
    timerRef.current = window.setTimeout(() => setOpen(false), CLOSE_DELAY_MS);
  };

  useEffect(() => clearTimer, []);

  useEffect(() => {
    if (!open || load.status !== 'idle') return;
    let ignore = false;
    async function run() {
      setLoad({ status: 'loading' });
      try {
        const score = await fetchOfferScore(offerId);
        if (!ignore) setLoad({ status: 'loaded', score });
      } catch {
        if (!ignore) setLoad({ status: 'error' });
      }
    }
    void run();
    return () => {
      ignore = true;
    };
    // Fetch once per badge: a later re-open reuses the loaded score.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') setOpen(false);
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [open]);

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const popoverHeight = popoverRef.current?.offsetHeight ?? 0;
    const spaceBelow = window.innerHeight - rect.bottom;
    const placement =
      spaceBelow < popoverHeight + VIEWPORT_MARGIN * 2 && rect.top > spaceBelow ? 'above' : 'below';
    const maxLeft = window.innerWidth - POPOVER_WIDTH - VIEWPORT_MARGIN;
    const left = Math.max(VIEWPORT_MARGIN, Math.min(rect.left, maxLeft));
    const top =
      placement === 'below'
        ? rect.bottom + VIEWPORT_MARGIN
        : rect.top - VIEWPORT_MARGIN - popoverHeight;
    setPosition({ top, left, placement });
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
    window.addEventListener('scroll', updatePosition, true);
    window.addEventListener('resize', updatePosition);
    return () => {
      window.removeEventListener('scroll', updatePosition, true);
      window.removeEventListener('resize', updatePosition);
    };
  }, [open, load, updatePosition]);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`red-flag-badge red-flag-${severity}`}
        aria-label={`Red flags ${redFlagsPercent}%, show details`}
        aria-describedby={open ? popoverId : undefined}
        aria-expanded={open}
        onMouseEnter={scheduleOpen}
        onMouseLeave={scheduleClose}
        onFocus={scheduleOpen}
        onBlur={scheduleClose}
        onClick={() => {
          clearTimer();
          setOpen((value) => !value);
        }}
      >
        <span aria-hidden="true">⚑</span>
        {redFlagsPercent}%
      </button>
      {open && (
        <RedFlagPopover
          popoverRef={popoverRef}
          id={popoverId}
          severity={severity}
          redFlagsPercent={redFlagsPercent}
          position={position}
          load={load}
          onMouseEnter={clearTimer}
          onMouseLeave={scheduleClose}
        />
      )}
    </>
  );
}

interface RedFlagPopoverProps {
  popoverRef: RefObject<HTMLDivElement | null>;
  id: string;
  severity: RedFlagSeverity;
  redFlagsPercent: number;
  position: Position | null;
  load: LoadState;
  onMouseEnter: () => void;
  onMouseLeave: () => void;
}

function RedFlagPopover({
  popoverRef,
  id,
  severity,
  redFlagsPercent,
  position,
  load,
  onMouseEnter,
  onMouseLeave,
}: RedFlagPopoverProps) {
  const details = load.status === 'loaded' ? extractRedFlagDetails(load.score?.rationale) : [];
  const style = position
    ? { top: position.top, left: position.left, width: POPOVER_WIDTH }
    : { top: -9999, left: -9999, width: POPOVER_WIDTH };

  return createPortal(
    <div
      ref={popoverRef}
      id={id}
      role="tooltip"
      className={`red-flag-popover red-flag-${severity}`}
      data-placement={position?.placement ?? 'below'}
      style={style}
      onMouseEnter={onMouseEnter}
      onMouseLeave={onMouseLeave}
    >
      <div className="flex items-center justify-between gap-3">
        <span className="flex items-center gap-2 font-semibold text-[var(--color-danger)]">
          <span aria-hidden="true">⚑</span>
          Red flags
        </span>
        <span className="red-flag-severity">
          {SEVERITY_LABEL[severity]} · {redFlagsPercent}%
        </span>
      </div>
      <div className="red-flag-meter" aria-hidden="true">
        <div style={{ width: `${Math.max(4, redFlagsPercent)}%` }} />
      </div>
      <RedFlagPopoverBody load={load} details={details} />
      <p className="mt-3 border-t border-[var(--color-border)] pt-2 text-xs text-[var(--color-text-muted)]">
        Click the score for the full breakdown.
      </p>
    </div>,
    document.body,
  );
}

function RedFlagPopoverBody({ load, details }: { load: LoadState; details: string[] }) {
  if (load.status === 'idle' || load.status === 'loading') {
    return (
      <div className="mt-3 flex flex-col gap-2" aria-label="Loading red flag details">
        <div className="red-flag-skeleton w-11/12" />
        <div className="red-flag-skeleton w-3/4" />
      </div>
    );
  }
  if (load.status === 'error') {
    return (
      <p className="mt-3 text-sm text-[var(--color-text-muted)]">Could not load the details.</p>
    );
  }
  if (details.length > 0) {
    return (
      <ul className="mt-3 flex flex-col gap-2 text-sm leading-snug">
        {details.map((detail) => (
          <li key={detail} className="red-flag-detail">
            {detail}
          </li>
        ))}
      </ul>
    );
  }
  const rationale = load.score?.rationale;
  return (
    <div className="mt-3 text-sm">
      <p className="text-[var(--color-text-muted)]">
        The matcher did not describe this red flag separately.
      </p>
      {rationale && <p className="red-flag-rationale mt-2 leading-snug">{rationale}</p>}
    </div>
  );
}
