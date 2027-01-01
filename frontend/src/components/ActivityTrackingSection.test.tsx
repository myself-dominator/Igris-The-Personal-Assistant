import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import {
  ActivityTrackingView,
  formatSourceStatusLabel,
  groupWatchesBySource,
  sourceGroupCheckboxState,
} from './ActivityTrackingSection';
import type { ActivityWatch, WatchSourcesMap } from '../lib/watches-api';

const makeWatch = (overrides: Partial<ActivityWatch>): ActivityWatch => ({
  id: 'w1',
  kind: 'youtube',
  target: '@sample',
  created_at: '2026-12-28T10:00:00Z',
  last_checked_at: '2026-12-29T10:00:00Z',
  last_error: null,
  baseline_at: '2026-12-28T10:05:00Z',
  resolved_channel_id: null,
  error_count: 0,
  backoff_until: null,
  paused: false,
  ...overrides,
});

const SAMPLE_SOURCES: WatchSourcesMap = {
  youtube: {
    supported: true,
    adapter: 'public_atom_feed',
    status: 'ready',
    available: true,
    detail: 'Public uploads Atom feed (no API key or cookies required).',
  },
  telegram: {
    supported: true,
    adapter: 'telegram_account',
    status: 'not_configured',
    available: false,
    detail: 'Personal Telegram account status: not_configured.',
  },
  whatsapp: {
    supported: true,
    adapter: 'windows_notification_bridge',
    status: 'package_identity_required',
    available: false,
    sender_only: true,
    detail: 'Register the sparse package to enable sender-only alerts.',
  },
  instagram: {
    supported: true,
    adapter: 'windows_notification_bridge',
    status: 'package_identity_required',
    available: false,
    sender_only: true,
    detail: 'Register the sparse package to enable sender-only alerts.',
  },
  gmail: {
    live_tracking_supported: false,
    briefing_supported: true,
    briefing_enabled: true,
    detail: 'Included in 1 PM / 9 PM IST briefings only. Real-time Gmail tracking is not implemented.',
  },
  gcalendar: {
    live_tracking_supported: false,
    briefing_supported: true,
    briefing_enabled: false,
    detail: 'Included in 1 PM / 9 PM IST briefings only. Real-time Calendar tracking is not implemented.',
  },
  gdrive: {
    live_tracking_supported: false,
    briefing_supported: false,
    briefing_enabled: false,
    detail: 'Sync and search only. Live Drive change tracking and briefing alerts are not implemented.',
  },
};

describe('ActivityTrackingSection', () => {
  it('offers a native file chooser alongside pasted subscription text', () => {
    const html = renderToStaticMarkup(
      <ActivityTrackingView watches={[]} sources={null} importOpen onImportFile={() => {}} />,
    );

    expect(html).toContain('Choose a subscriptions file');
    expect(html).toContain('type="file"');
    expect(html).toContain('accept=".csv,.opml,.xml,.txt,text/csv"');
    expect(html).toContain('aria-label="YouTube subscriptions import text"');
  });

  it('groups targets by source and computes checkbox states accurately', () => {
    const watches: ActivityWatch[] = [
      makeWatch({ id: 'yt1', kind: 'youtube', target: '@chan1', paused: false }),
      makeWatch({ id: 'yt2', kind: 'youtube', target: '@chan2', paused: true }),
      makeWatch({ id: 'tg1', kind: 'telegram_channel', target: '@news', paused: false }),
      makeWatch({ id: 'tg2', kind: 'telegram_sender', target: '@alice', paused: false }),
      makeWatch({ id: 'wa1', kind: 'whatsapp_sender', target: 'Alice Example', paused: true }),
      makeWatch({ id: 'ig1', kind: 'instagram_sender', target: 'Bob Example', paused: false }),
    ];

    const grouped = groupWatchesBySource(watches);
    expect(grouped.youtube.map((w) => w.id)).toEqual(['yt1', 'yt2']);
    expect(grouped.telegram.map((w) => w.id)).toEqual(['tg1', 'tg2']);
    expect(grouped.whatsapp.map((w) => w.id)).toEqual(['wa1']);
    expect(grouped.instagram.map((w) => w.id)).toEqual(['ig1']);

    expect(sourceGroupCheckboxState([])).toBe('empty');
    expect(sourceGroupCheckboxState(grouped.youtube)).toBe('indeterminate');
    expect(sourceGroupCheckboxState(grouped.telegram)).toBe('checked');
    expect(sourceGroupCheckboxState(grouped.whatsapp)).toBe('unchecked');
    expect(formatSourceStatusLabel(SAMPLE_SOURCES.telegram)).toBe('Not configured');
    expect(formatSourceStatusLabel(SAMPLE_SOURCES.whatsapp)).toBe('Bridge package required');
  });

  it('renders grouped checkboxes, pause/resume controls, honest statuses, and briefing-only Google controls without a Drive toggle', () => {
    const watches: ActivityWatch[] = [
      makeWatch({
        id: 'yt1',
        kind: 'youtube',
        target: '@chan1',
        resolved_channel_id: 'UCaaaaaaaaaaaaaaaaaaaaaa',
        paused: false,
      }),
      makeWatch({
        id: 'yt2',
        kind: 'youtube',
        target: '@chan2',
        paused: true,
        last_error: 'HTTP 429',
      }),
      makeWatch({ id: 'yt3', kind: 'youtube', target: '@chan3' }),
      makeWatch({ id: 'yt4', kind: 'youtube', target: '@chan4' }),
      makeWatch({ id: 'yt5', kind: 'youtube', target: '@chan5' }),
      makeWatch({ id: 'yt6', kind: 'youtube', target: '@chan6' }),
      makeWatch({ id: 'tg1', kind: 'telegram_channel', target: '@newschan' }),
      makeWatch({ id: 'tg2', kind: 'telegram_sender', target: '@privatesender' }),
      makeWatch({ id: 'wa1', kind: 'whatsapp_sender', target: 'Alice Example', paused: true }),
      makeWatch({ id: 'ig1', kind: 'instagram_sender', target: 'Bob Example' }),
    ];

    const html = renderToStaticMarkup(
      <ActivityTrackingView
        watches={watches}
        sources={SAMPLE_SOURCES}
        onToggleImport={() => {}}
        onYoutubeFilterChange={() => {}}
      />,
    );

    expect(html).toContain('aria-label="YouTube tracking"');
    expect(html).toContain('aria-label="Telegram tracking"');
    expect(html).toContain('aria-label="WhatsApp tracking"');
    expect(html).toContain('aria-label="Instagram tracking"');
    expect(html).toContain('aria-label="Track @chan1"');
    expect(html).toContain('aria-label="Track @chan2"');
    expect(html).toContain('aria-label="Filter YouTube channels"');
    expect(html).toContain('UCaaaaaaaaaaaaaaaaaaaaaa');
    expect(html).toContain('Baselined');
    expect(html).toContain('HTTP 429');
    expect(html).toContain('Sender (sender-only)');
    expect(html).toContain('Bridge package required');
    expect(html).toContain('data-watch-state="paused"');
    expect(html).toContain('Resume');
    expect(html).toContain('Pause');
    expect(html).toContain('aria-label="Include Gmail in scheduled briefings"');
    expect(html).toContain('aria-label="Include Google Calendar in scheduled briefings"');
    expect(html).toContain('Google Drive — sync and search only');
    expect(html).not.toContain('Include Google Drive');
    expect(html).not.toContain('Track Google Drive');
    expect(html).toContain('Import subscriptions');
  });
});
