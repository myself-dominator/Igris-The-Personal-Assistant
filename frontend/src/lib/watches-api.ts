import { apiFetch } from './api';

export type WatchKind =
  | 'youtube'
  | 'telegram_channel'
  | 'telegram_sender'
  | 'whatsapp_sender'
  | 'instagram_sender';

export interface ActivityWatch {
  id: string;
  kind: WatchKind;
  target: string;
  label?: string | null;
  created_at: string;
  last_checked_at: string | null;
  last_error: string | null;
  baseline_at: string | null;
  resolved_channel_id: string | null;
  error_count: number;
  backoff_until: string | null;
  paused: boolean;
}

export interface WatchSourceStatus {
  supported: boolean;
  adapter: string;
  status: string;
  available: boolean;
  sender_only?: boolean;
  detail: string;
}

export interface GoogleTrackingCapability {
  live_tracking_supported: boolean;
  briefing_supported: boolean;
  briefing_enabled: boolean;
  detail: string;
}

export interface WatchSourcesMap {
  youtube: WatchSourceStatus;
  telegram: WatchSourceStatus;
  whatsapp: WatchSourceStatus;
  instagram: WatchSourceStatus;
  gmail: GoogleTrackingCapability;
  gcalendar: GoogleTrackingCapability;
  gdrive: GoogleTrackingCapability;
}

export interface WatchListResponse {
  watches: ActivityWatch[];
  sources: WatchSourcesMap;
  coverage?: string;
}

export interface WatchImportResponse {
  imported: number;
  skipped: number;
  invalid: number;
  watches: ActivityWatch[];
  coverage: string;
}

async function readError(res: Response, fallback: string): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === 'string' && body.detail.trim()) return body.detail;
  } catch {
    // ignore malformed error JSON
  }
  return `${fallback} (HTTP ${res.status})`;
}

export async function fetchActivityWatches(): Promise<WatchListResponse> {
  const res = await apiFetch('/v1/tasks/watches');
  if (!res.ok) throw new Error(await readError(res, 'Failed to load activity watches'));
  return res.json();
}

export async function createActivityWatch(
  kind: WatchKind,
  target: string,
): Promise<{ watch: ActivityWatch; created?: boolean }> {
  const res = await apiFetch('/v1/tasks/watches', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind, target }),
  });
  if (!res.ok) throw new Error(await readError(res, 'Failed to save watch'));
  return res.json();
}

export async function setActivityWatchPaused(
  watchId: string,
  paused: boolean,
): Promise<{ watch: ActivityWatch }> {
  const res = await apiFetch(`/v1/tasks/watches/${encodeURIComponent(watchId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paused }),
  });
  if (!res.ok) throw new Error(await readError(res, 'Failed to update watch state'));
  return res.json();
}

export async function setActivityWatchesBulkPaused(
  paused: boolean,
  kinds?: WatchKind[],
): Promise<{ updated: number; paused: boolean }> {
  const res = await apiFetch('/v1/tasks/watches/bulk-state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paused, kinds }),
  });
  if (!res.ok) throw new Error(await readError(res, 'Failed to update watch group'));
  return res.json();
}

export async function deleteActivityWatch(watchId: string): Promise<void> {
  const res = await apiFetch(`/v1/tasks/watches/${encodeURIComponent(watchId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error(await readError(res, 'Failed to remove watch'));
}

export async function importYouTubeWatchSubscriptions(
  subscriptionsText: string,
): Promise<WatchImportResponse> {
  const res = await apiFetch('/v1/tasks/watches/import', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ subscriptions_text: subscriptionsText }),
  });
  if (!res.ok) throw new Error(await readError(res, 'Failed to import YouTube subscriptions'));
  return res.json();
}

export async function setBriefingSourceEnabled(
  source: 'email' | 'calendar',
  enabled: boolean,
): Promise<{ source: 'email' | 'calendar'; enabled: boolean; sources: WatchSourcesMap }> {
  const res = await apiFetch('/v1/tasks/watches/briefing-sources', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source, enabled }),
  });
  if (!res.ok) throw new Error(await readError(res, 'Failed to update briefing preference'));
  return res.json();
}
