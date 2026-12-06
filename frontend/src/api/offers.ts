import { apiClient } from './client';
import type { components } from './schema';

export type OfferSummary = components['schemas']['OfferSummary'];
export type OfferListResponse = components['schemas']['OfferListResponse'];
export type IngestResponse = components['schemas']['IngestResponse'];
export type OfferEdit = components['schemas']['OfferEdit'];

export type AppliedView = 'fresh' | 'applied' | 'all';

export const APPLIED_VIEWS: AppliedView[] = ['fresh', 'applied', 'all'];

export interface OfferListFilters {
  source?: string;
  remote?: boolean;
  seniority?: string;
  minSalary?: number;
  minScore?: number;
  /**
   * fresh (default): leave out offers applied to within the last 30 days (directly or through
   * a repost of the same job elsewhere); they come back once that has passed.
   * applied: only those offers, shown crossed out. all: no filtering on applications.
   */
  appliedView?: AppliedView;
  showHidden?: boolean;
  showExpired?: boolean;
}

export interface OfferListPage {
  limit: number;
  offset: number;
}

export type OfferOrderBy = 'posted_at' | 'score_percent';
export type OfferOrder = 'asc' | 'desc';

export interface OfferListSort {
  orderBy: OfferOrderBy;
  order: OfferOrder;
}

function appliedStatusParam(view: AppliedView): 'fresh' | 'applied' | undefined {
  return view === 'all' ? undefined : view;
}

export async function fetchOffers(
  filters: OfferListFilters,
  sort: OfferListSort,
  page: OfferListPage,
): Promise<OfferListResponse> {
  const { data, error } = await apiClient.GET('/offers', {
    params: {
      query: {
        source: filters.source,
        remote: filters.remote,
        seniority: filters.seniority,
        // The filter compares estimated take-home pay, so UoP and B2B offers are comparable.
        min_net_salary: filters.minSalary,
        min_score: filters.minScore,
        // Mirrors show_hidden's "excluded unless opted in" semantics: recently applied
        // offers stay out of the list unless the applied or all view is picked.
        applied_status: appliedStatusParam(filters.appliedView ?? 'fresh'),
        show_hidden: filters.showHidden,
        show_expired: filters.showExpired,
        order_by: sort.orderBy,
        order: sort.order,
        limit: page.limit,
        offset: page.offset,
      },
    },
  });

  if (error) {
    throw new Error('failed to load offers');
  }

  return data;
}

export async function triggerIngest(source: string): Promise<IngestResponse> {
  const { data, error } = await apiClient.POST('/ingest/{source}', {
    params: { path: { source } },
  });

  if (error) {
    throw new Error(`failed to trigger ingest for ${source}`);
  }

  return data;
}

export async function patchOffer(offerId: number, edit: OfferEdit): Promise<OfferSummary> {
  const { data, error } = await apiClient.PATCH('/offers/{offer_id}', {
    params: { path: { offer_id: offerId } },
    body: edit,
  });

  if (error) {
    throw new Error(`failed to update offer ${offerId}`);
  }

  return data;
}

export async function previewOfferCleanup(
  olderThan: string,
): Promise<{ would_delete: number; would_skip: number }> {
  const { data, error } = await apiClient.GET('/offers/cleanup-preview', {
    params: { query: { older_than: olderThan } },
  });
  if (error) {
    throw new Error('failed to preview offer cleanup');
  }
  return data;
}

export async function deleteOffers(
  olderThan: string,
): Promise<{ deleted: number; skipped: number }> {
  const { data, error } = await apiClient.DELETE('/offers', {
    params: { query: { older_than: olderThan } },
  });
  if (error) {
    throw new Error('failed to delete offers');
  }
  return data;
}
