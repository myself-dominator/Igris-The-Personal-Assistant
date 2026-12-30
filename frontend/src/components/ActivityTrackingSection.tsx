import { useCallback, useEffect, useRef, useState } from 'react';
import { Bell, Pause, Play, RefreshCw, Search, Trash2, Upload, Plus } from 'lucide-react';
import { apiFetch } from '../lib/api';
import {
  createActivityWatch,
  deleteActivityWatch,
  fetchActivityWatches,
  importYouTubeWatchSubscriptions,
  setActivityWatchesBulkPaused,
  setActivityWatchPaused,
  setBriefingSourceEnabled,
  type ActivityWatch,
  type WatchImportResponse,
  type WatchKind,
  type WatchSourceStatus,
  type WatchSourcesMap,
} from '../lib/watches-api';

export type TrackingSourceGroupId = 'youtube' | 'telegram' | 'whatsapp' | 'instagram';

export interface GroupedWatches {
  youtube: ActivityWatch[];
  telegram: ActivityWatch[];
  whatsapp: ActivityWatch[];
  instagram: ActivityWatch[];
}

export type GroupCheckboxState = 'empty' | 'checked' | 'unchecked' | 'indeterminate';

const SOURCE_META: Record<
  TrackingSourceGroupId,
  {
    title: string;
    kinds: WatchKind[];
    description: string;
    placeholder: string;
    addLabel: string;
  }
> = {
  youtube: {
    title: 'YouTube',
    kinds: ['youtube'],
    description: 'Public uploads Atom feed (no API key or cookies). Existing uploads are baselined on first poll.',
    placeholder: '@handle, UC... channel ID, or https://youtube.com/...',
    addLabel: 'Add channel',
  },
  telegram: {
    title: 'Telegram',
    kinds: ['telegram_channel', 'telegram_sender'],
    description: 'Requires your locally signed-in personal Telegram account. Private sender alerts are sender-only.',
    placeholder: '@username, https://t.me/..., or peer ID',
    addLabel: 'Add target',
  },
  whatsapp: {
    title: 'WhatsApp',
    kinds: ['whatsapp_sender'],
    description: 'Sender-only via the Windows notification bridge. Message content is never stored.',
    placeholder: 'Exact sender name in Windows notifications',
    addLabel: 'Add sender',
  },
  instagram: {
    title: 'Instagram',
    kinds: ['instagram_sender'],
    description: 'Sender-only via the Windows notification bridge. Message content is never stored.',
    placeholder: 'Exact sender name in Windows notifications',
    addLabel: 'Add sender',
  },
};

export function groupWatchesBySource(watches: ActivityWatch[]): GroupedWatches {
  const groups: GroupedWatches = {
    youtube: [],
    telegram: [],
    whatsapp: [],
    instagram: [],
  };
  for (const watch of watches) {
    if (watch.kind === 'youtube') groups.youtube.push(watch);
    else if (watch.kind === 'telegram_channel' || watch.kind === 'telegram_sender') groups.telegram.push(watch);
    else if (watch.kind === 'whatsapp_sender') groups.whatsapp.push(watch);
    else if (watch.kind === 'instagram_sender') groups.instagram.push(watch);
  }
  return groups;
}

export function sourceGroupCheckboxState(watches: ActivityWatch[]): GroupCheckboxState {
  if (watches.length === 0) return 'empty';
  let activeCount = 0;
  for (const w of watches) {
    if (!w.paused) activeCount += 1;
  }
  if (activeCount === 0) return 'unchecked';
  if (activeCount === watches.length) return 'checked';
  return 'indeterminate';
}

export function formatSourceStatusLabel(source: WatchSourceStatus | undefined): string {
  if (!source) return 'Unknown';
  const map: Record<string, string> = {
    ready: 'Ready',
    supported_ready: 'Bridge ready',
    not_configured: 'Not configured',
    telethon_not_installed: 'Telethon missing',
    invalid_credentials: 'Invalid credentials',
    session_unauthorized: 'Sign-in required',
    session_unavailable: 'Session unavailable',
    insecure_permissions: 'Check permissions',
    unsafe_path: 'Unsafe path',
    package_identity_required: 'Bridge package required',
    permission_denied: 'Permission denied',
    permission_unspecified: 'Permission needed',
    bridge_not_running: 'Bridge not running',
    absent_desktop_app: 'Desktop app missing',
    unattributable_hidden_preview: 'Hidden previews',
    no_attributable_notifications: 'Waiting for notifications',
  };
  return map[source.status] ?? source.status.replace(/_/g, ' ');
}

function kindBadgeLabel(kind: WatchKind): string {
  if (kind === 'telegram_channel') return 'Channel';
  if (kind === 'telegram_sender') return 'Sender (sender-only)';
  if (kind === 'whatsapp_sender' || kind === 'instagram_sender') return 'Sender-only';
  return 'Channel';
}

function GroupHeaderCheckbox({
  label,
  state,
  disabled,
  onToggle,
}: {
  label: string;
  state: GroupCheckboxState;
  disabled: boolean;
  onToggle: (nextActive: boolean) => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = state === 'indeterminate';
  }, [state]);

  if (state === 'empty') return null;
  const checked = state === 'checked';
  return (
    <input
      ref={ref}
      type="checkbox"
      checked={checked}
      disabled={disabled}
      aria-label={label}
      onChange={() => onToggle(state !== 'checked')}
      style={{ accentColor: 'var(--color-accent)', cursor: disabled ? 'default' : 'pointer' }}
    />
  );
}

export interface ActivityTrackingViewProps {
  watches: ActivityWatch[];
  sources: WatchSourcesMap | null;
  loading?: boolean;
  error?: string;
  busyKey?: string | null;
  youtubeFilter?: string;
  onYoutubeFilterChange?: (value: string) => void;
  addTargets?: Record<TrackingSourceGroupId, string>;
  telegramKind?: 'telegram_channel' | 'telegram_sender';
  onAddTargetChange?: (group: TrackingSourceGroupId, value: string) => void;
  onTelegramKindChange?: (kind: 'telegram_channel' | 'telegram_sender') => void;
  onAddWatch?: (group: TrackingSourceGroupId) => void;
  onToggleWatch?: (watch: ActivityWatch, nextActive: boolean) => void;
  onToggleGroup?: (group: TrackingSourceGroupId, nextActive: boolean) => void;
  onRemoveWatch?: (watch: ActivityWatch) => void;
  onToggleBriefingSource?: (source: 'email' | 'calendar', enabled: boolean) => void;
  onRefresh?: () => void;
  importOpen?: boolean;
  onToggleImport?: () => void;
  importText?: string;
  onImportTextChange?: (value: string) => void;
  onImportFile?: (file: File) => void;
  onSubmitImport?: () => void;
  importResult?: WatchImportResponse | null;
  importError?: string;
  coverage?: string;
}

export function ActivityTrackingView({
  watches,
  sources,
  loading = false,
  error = '',
  busyKey = null,
  youtubeFilter = '',
  onYoutubeFilterChange,
  addTargets = { youtube: '', telegram: '', whatsapp: '', instagram: '' },
  telegramKind = 'telegram_channel',
  onAddTargetChange,
  onTelegramKindChange,
  onAddWatch,
  onToggleWatch,
  onToggleGroup,
  onRemoveWatch,
  onToggleBriefingSource,
  onRefresh,
  importOpen = false,
  onToggleImport,
  importText = '',
  onImportTextChange,
  onImportFile,
  onSubmitImport,
  importResult = null,
  importError = '',
  coverage = '',
}: ActivityTrackingViewProps) {
  const grouped = groupWatchesBySource(watches);
  const activeTotal = watches.filter((w) => !w.paused).length;
  const pausedTotal = watches.length - activeTotal;
  const normalizedFilter = youtubeFilter.trim().toLowerCase();

  const sourceOrder: TrackingSourceGroupId[] = ['youtube', 'telegram', 'whatsapp', 'instagram'];

  return (
    <div className="space-y-4">
      {/* Header summary */}
      <div
        className="rounded-xl p-5"
        style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
      >
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Bell size={16} style={{ color: 'var(--color-accent-purple)' }} />
              <h3 className="text-sm font-semibold" style={{ color: 'var(--color-text)' }}>
                Activity Tracking
              </h3>
            </div>
            <p className="text-xs mt-1" style={{ color: 'var(--color-text-secondary)' }}>
              Check or pause saved targets by source. Clear watch commands sent in chat create and update these exact rows.
            </p>
            <div className="flex items-center gap-3 mt-2 text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
              <span>{watches.length} saved</span>
              <span style={{ color: 'var(--color-success)' }}>{activeTotal} active</span>
              <span>{pausedTotal} paused</span>
            </div>
          </div>
          {onRefresh && (
            <button
              type="button"
              onClick={onRefresh}
              disabled={loading || busyKey !== null}
              className="inline-flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-md cursor-pointer disabled:opacity-50"
              style={{
                background: 'var(--color-bg)',
                border: '1px solid var(--color-border)',
                color: 'var(--color-text-secondary)',
              }}
            >
              <RefreshCw size={12} className={loading ? 'animate-spin' : ''} />
              Refresh
            </button>
          )}
        </div>
        {error && (
          <p role="alert" className="text-xs mt-3" style={{ color: 'var(--color-error)' }}>
            {error}
          </p>
        )}
      </div>

      {/* Supported tracking source groups */}
      {sourceOrder.map((groupId) => {
        const meta = SOURCE_META[groupId];
        const allItems = grouped[groupId];
        const visibleItems =
          groupId === 'youtube' && normalizedFilter
            ? allItems.filter(
                (w) =>
                  w.target.toLowerCase().includes(normalizedFilter) ||
                  (w.label || '').toLowerCase().includes(normalizedFilter) ||
                  (w.resolved_channel_id || '').toLowerCase().includes(normalizedFilter),
              )
            : allItems;
        const groupState = sourceGroupCheckboxState(allItems);
        const srcStatus = sources?.[groupId];
        const groupActiveCount = allItems.filter((w) => !w.paused).length;
        const groupPausedCount = allItems.length - groupActiveCount;
        const groupBusy = busyKey === `group:${groupId}` || busyKey === `add:${groupId}`;
        const addDisabled = groupBusy || !(addTargets[groupId] || '').trim();

        return (
          <section
            key={groupId}
            aria-label={`${meta.title} tracking`}
            className="rounded-xl p-5"
            style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
          >
            <div className="flex items-start justify-between gap-3 flex-wrap mb-3">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2.5 flex-wrap">
                  <GroupHeaderCheckbox
                    label={`Track all ${meta.title} targets`}
                    state={groupState}
                    disabled={groupBusy}
                    onToggle={(nextActive) => onToggleGroup?.(groupId, nextActive)}
                  />
                  <h4 className="text-sm font-semibold" style={{ color: 'var(--color-text)' }}>
                    {meta.title}
                  </h4>
                  <span
                    className="text-[10px] px-2 py-0.5 rounded-full font-medium"
                    style={{
                      background: srcStatus?.available
                        ? 'color-mix(in srgb, var(--color-success) 14%, transparent)'
                        : 'var(--color-bg)',
                      border: `1px solid ${
                        srcStatus?.available
                          ? 'color-mix(in srgb, var(--color-success) 32%, transparent)'
                          : 'var(--color-border)'
                      }`,
                      color: srcStatus?.available ? 'var(--color-success)' : 'var(--color-text-secondary)',
                    }}
                  >
                    {formatSourceStatusLabel(srcStatus)}
                  </span>
                  {allItems.length > 0 && (
                    <span className="text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
                      {groupActiveCount} active · {groupPausedCount} paused
                    </span>
                  )}
                </div>
                <p className="text-xs mt-1" style={{ color: 'var(--color-text-tertiary)' }}>
                  {srcStatus && !srcStatus.available && srcStatus.detail ? srcStatus.detail : meta.description}
                </p>
              </div>
              {groupId === 'youtube' && onToggleImport && (
                <button
                  type="button"
                  onClick={onToggleImport}
                  className="inline-flex items-center gap-1.5 text-xs px-2.5 py-1.5 rounded-md cursor-pointer"
                  style={{
                    background: 'var(--color-bg)',
                    border: '1px solid var(--color-border)',
                    color: 'var(--color-text-secondary)',
                  }}
                >
                  <Upload size={12} />
                  {importOpen ? 'Close import' : 'Import subscriptions'}
                </button>
              )}
            </div>

            {/* Add form */}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (!addDisabled) onAddWatch?.(groupId);
              }}
              className="flex gap-2 flex-wrap mb-3"
            >
              {groupId === 'telegram' && (
                <select
                  aria-label="Telegram target type"
                  value={telegramKind}
                  onChange={(e) =>
                    onTelegramKindChange?.(
                      e.target.value === 'telegram_sender' ? 'telegram_sender' : 'telegram_channel',
                    )
                  }
                  className="text-xs px-2.5 py-2 rounded-lg outline-none"
                  style={{
                    background: 'var(--color-bg)',
                    border: '1px solid var(--color-border)',
                    color: 'var(--color-text)',
                  }}
                >
                  <option value="telegram_channel">Channel posts</option>
                  <option value="telegram_sender">Private sender (sender-only)</option>
                </select>
              )}
              <input
                type="text"
                aria-label={`${meta.title} target`}
                placeholder={meta.placeholder}
                value={addTargets[groupId] || ''}
                onChange={(e) => onAddTargetChange?.(groupId, e.target.value)}
                className="flex-1 min-w-[200px] text-xs px-3 py-2 rounded-lg outline-none"
                style={{
                  background: 'var(--color-bg)',
                  border: '1px solid var(--color-border)',
                  color: 'var(--color-text)',
                }}
              />
              <button
                type="submit"
                disabled={addDisabled}
                className="inline-flex items-center gap-1.5 text-xs px-3 py-2 rounded-lg font-medium cursor-pointer disabled:opacity-50"
                style={{
                  background: 'var(--color-accent-purple)',
                  color: 'var(--color-on-accent)',
                }}
              >
                <Plus size={12} />
                {meta.addLabel}
              </button>
            </form>

            {/* YouTube subscription import drawer */}
            {groupId === 'youtube' && importOpen && (
              <div
                className="rounded-lg p-3 mb-3 space-y-2"
                style={{ background: 'var(--color-bg)', border: '1px solid var(--color-border)' }}
              >
                <p className="text-[11px]" style={{ color: 'var(--color-text-secondary)' }}>
                  Choose a Google Takeout <code>subscriptions.csv</code> or paste its contents below. You can also use an OPML export or a list of channels.
                </p>
                {onImportFile && (
                  <label className="block min-w-0 text-xs">
                    <span className="mb-1 block">Choose a subscriptions file</span>
                    <input
                      type="file"
                      accept=".csv,.opml,.xml,.txt,text/csv"
                      disabled={Boolean(busyKey)}
                      className="block w-full min-w-0 text-xs file:mr-2 file:rounded-md file:border-0 file:px-2 file:py-1 file:cursor-pointer disabled:opacity-50"
                      onChange={(event) => {
                        const file = event.currentTarget.files?.[0];
                        event.currentTarget.value = '';
                        if (file) onImportFile(file);
                      }}
                    />
                  </label>
                )}
                <textarea
                  aria-label="YouTube subscriptions import text"
                  rows={4}
                  value={importText}
                  onChange={(e) => onImportTextChange?.(e.target.value)}
                  disabled={Boolean(busyKey)}
                  placeholder="Channel Id,Channel Url,Channel Title&#10;UC...,https://www.youtube.com/channel/UC...,Channel Name"
                  className="w-full text-xs px-2.5 py-2 rounded-md outline-none resize-y"
                  style={{
                    background: 'var(--color-surface)',
                    border: '1px solid var(--color-border)',
                    color: 'var(--color-text)',
                  }}
                />
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <button
                    type="button"
                    disabled={Boolean(busyKey) || !importText.trim()}
                    onClick={() => onSubmitImport?.()}
                    className="inline-flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-md font-medium cursor-pointer disabled:opacity-50"
                    style={{
                      background: 'var(--color-accent)',
                      color: 'var(--color-on-accent)',
                    }}
                  >
                    <Upload size={12} />
                    {busyKey === 'import:youtube' ? 'Importing…' : busyKey === 'read:youtube' ? 'Reading…' : 'Import'}
                  </button>
                  {importResult && (
                    <span className="text-[11px]" style={{ color: 'var(--color-success)' }}>
                      Imported {importResult.imported}, skipped {importResult.skipped}, invalid {importResult.invalid}.
                    </span>
                  )}
                </div>
                {importError && (
                  <p role="alert" className="text-[11px]" style={{ color: 'var(--color-error)' }}>
                    {importError}
                  </p>
                )}
                {coverage && (
                  <p className="text-[10px]" style={{ color: 'var(--color-text-tertiary)' }}>
                    {coverage}
                  </p>
                )}
              </div>
            )}

            {/* Filter for larger YouTube subscription lists */}
            {groupId === 'youtube' && allItems.length > 5 && onYoutubeFilterChange && (
              <div className="relative mb-2.5">
                <Search
                  size={12}
                  style={{
                    position: 'absolute',
                    left: 10,
                    top: '50%',
                    transform: 'translateY(-50%)',
                    color: 'var(--color-text-tertiary)',
                  }}
                />
                <input
                  type="text"
                  aria-label="Filter YouTube channels"
                  value={youtubeFilter}
                  onChange={(e) => onYoutubeFilterChange(e.target.value)}
                  placeholder={`Filter ${allItems.length} YouTube channels...`}
                  className="w-full text-xs pl-7 pr-3 py-1.5 rounded-lg outline-none"
                  style={{
                    background: 'var(--color-bg)',
                    border: '1px solid var(--color-border)',
                    color: 'var(--color-text)',
                  }}
                />
              </div>
            )}

            {/* Saved targets */}
            {allItems.length === 0 ? (
              <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
                No saved {meta.title} targets yet.
              </p>
            ) : visibleItems.length === 0 ? (
              <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
                No saved {meta.title} targets match “{youtubeFilter}”.
              </p>
            ) : (
              <div className="space-y-2 max-h-80 overflow-y-auto pr-1">
                {visibleItems.map((watch) => {
                  const rowBusy = busyKey === `watch:${watch.id}`;
                  const isActive = !watch.paused;
                  return (
                    <div
                      key={watch.id}
                      data-watch-id={watch.id}
                      data-watch-state={watch.paused ? 'paused' : 'active'}
                      className="flex items-start justify-between gap-3 p-3 rounded-lg"
                      style={{
                        background: 'var(--color-bg)',
                        border: '1px solid var(--color-border)',
                        opacity: watch.paused ? 0.78 : 1,
                      }}
                    >
                      <label className="flex items-start gap-2.5 min-w-0 flex-1 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={isActive}
                          disabled={rowBusy}
                          aria-label={`Track ${watch.label || watch.target}`}
                          onChange={(e) => onToggleWatch?.(watch, e.target.checked)}
                          className="mt-0.5 shrink-0"
                          style={{ accentColor: 'var(--color-accent)', cursor: rowBusy ? 'default' : 'pointer' }}
                        />
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span title={watch.target} className="text-xs font-medium break-words" style={{ color: 'var(--color-text)' }}>
                              {watch.label || watch.target}
                            </span>
                            {groupId !== 'youtube' && (
                              <span
                                className="text-[10px] px-1.5 py-0.5 rounded"
                                style={{
                                  background: 'var(--color-surface)',
                                  border: '1px solid var(--color-border)',
                                  color: 'var(--color-text-secondary)',
                                }}
                              >
                                {kindBadgeLabel(watch.kind)}
                              </span>
                            )}
                            <span
                              className="text-[10px] px-1.5 py-0.5 rounded font-medium"
                              style={{
                                background: watch.paused
                                  ? 'var(--color-surface)'
                                  : 'color-mix(in srgb, var(--color-success) 14%, transparent)',
                                color: watch.paused ? 'var(--color-text-secondary)' : 'var(--color-success)',
                                border: `1px solid ${
                                  watch.paused
                                    ? 'var(--color-border)'
                                    : 'color-mix(in srgb, var(--color-success) 28%, transparent)'
                                }`,
                              }}
                            >
                              {watch.paused ? 'Paused' : 'Active'}
                            </span>
                            {watch.baseline_at && (
                              <span className="text-[10px]" style={{ color: 'var(--color-text-tertiary)' }}>
                                Baselined
                              </span>
                            )}
                          </div>
                          {watch.resolved_channel_id && watch.resolved_channel_id !== watch.target && (
                            <div className="text-[10px] mt-0.5 font-mono" style={{ color: 'var(--color-text-tertiary)' }}>
                              {watch.resolved_channel_id}
                            </div>
                          )}
                          {watch.last_error && (
                            <div className="text-[11px] mt-1 break-words" style={{ color: 'var(--color-error)' }}>
                              {watch.last_error}
                            </div>
                          )}
                        </div>
                      </label>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <button
                          type="button"
                          disabled={rowBusy}
                          onClick={() => onToggleWatch?.(watch, watch.paused)}
                          className="inline-flex items-center gap-1 text-[11px] px-2 py-1 rounded cursor-pointer disabled:opacity-40"
                          style={{
                            background: 'var(--color-surface)',
                            border: '1px solid var(--color-border)',
                            color: 'var(--color-text-secondary)',
                          }}
                          title={watch.paused ? 'Resume tracking' : 'Pause tracking'}
                        >
                          {watch.paused ? <Play size={10} /> : <Pause size={10} />}
                          {watch.paused ? 'Resume' : 'Pause'}
                        </button>
                        <button
                          type="button"
                          disabled={rowBusy}
                          aria-label={`Remove ${watch.target}`}
                          onClick={() => onRemoveWatch?.(watch)}
                          className="p-1.5 rounded cursor-pointer disabled:opacity-40"
                          style={{ color: 'var(--color-text-tertiary)' }}
                          title="Remove target"
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        );
      })}

      {/* Google Sources — expose only real working controls */}
      <section
        aria-label="Google sources"
        className="rounded-xl p-5"
        style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
      >
        <h4 className="text-sm font-semibold mb-1" style={{ color: 'var(--color-text)' }}>
          Google Sources
        </h4>
        <p className="text-xs mb-3" style={{ color: 'var(--color-text-tertiary)' }}>
          Real-time Gmail, Calendar, and Drive change tracking is not implemented. Only working 1 PM / 9 PM IST briefing toggles are exposed below.
        </p>
        <div className="space-y-2">
          <label
            className="flex items-start gap-2.5 p-3 rounded-lg cursor-pointer"
            style={{ background: 'var(--color-bg)', border: '1px solid var(--color-border)' }}
          >
            <input
              type="checkbox"
              checked={Boolean(sources?.gmail.briefing_enabled)}
              disabled={!sources || busyKey === 'briefing:email'}
              aria-label="Include Gmail in scheduled briefings"
              onChange={(e) => onToggleBriefingSource?.('email', e.target.checked)}
              className="mt-0.5 shrink-0"
              style={{ accentColor: 'var(--color-accent)' }}
            />
            <div className="min-w-0">
              <div className="text-xs font-medium" style={{ color: 'var(--color-text)' }}>
                Gmail — scheduled briefings only
              </div>
              <div className="text-[11px] mt-0.5" style={{ color: 'var(--color-text-tertiary)' }}>
                {sources?.gmail.detail ?? 'Included in 1 PM / 9 PM IST briefings only. Real-time Gmail tracking is not implemented.'}
              </div>
            </div>
          </label>

          <label
            className="flex items-start gap-2.5 p-3 rounded-lg cursor-pointer"
            style={{ background: 'var(--color-bg)', border: '1px solid var(--color-border)' }}
          >
            <input
              type="checkbox"
              checked={Boolean(sources?.gcalendar.briefing_enabled)}
              disabled={!sources || busyKey === 'briefing:calendar'}
              aria-label="Include Google Calendar in scheduled briefings"
              onChange={(e) => onToggleBriefingSource?.('calendar', e.target.checked)}
              className="mt-0.5 shrink-0"
              style={{ accentColor: 'var(--color-accent)' }}
            />
            <div className="min-w-0">
              <div className="text-xs font-medium" style={{ color: 'var(--color-text)' }}>
                Google Calendar — scheduled briefings only
              </div>
              <div className="text-[11px] mt-0.5" style={{ color: 'var(--color-text-tertiary)' }}>
                {sources?.gcalendar.detail ?? 'Included in 1 PM / 9 PM IST briefings only. Real-time Calendar tracking is not implemented.'}
              </div>
            </div>
          </label>

          <div
            className="p-3 rounded-lg"
            style={{ background: 'var(--color-bg)', border: '1px dashed var(--color-border)' }}
          >
            <div className="text-xs font-medium" style={{ color: 'var(--color-text-secondary)' }}>
              Google Drive — sync and search only
            </div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--color-text-tertiary)' }}>
              {sources?.gdrive.detail ?? 'Sync and search only. Live Drive change tracking and briefing alerts are not implemented.'}
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}

export function ActivityTrackingSection() {
  const [watches, setWatches] = useState<ActivityWatch[]>([]);
  const [sources, setSources] = useState<WatchSourcesMap | null>(null);
  const [coverage, setCoverage] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [youtubeFilter, setYoutubeFilter] = useState('');
  const [addTargets, setAddTargets] = useState<Record<TrackingSourceGroupId, string>>({
    youtube: '',
    telegram: '',
    whatsapp: '',
    instagram: '',
  });
  const [telegramKind, setTelegramKind] = useState<'telegram_channel' | 'telegram_sender'>('telegram_channel');
  const [importOpen, setImportOpen] = useState(false);
  const [importText, setImportText] = useState('');
  const [importResult, setImportResult] = useState<WatchImportResponse | null>(null);
  const [importError, setImportError] = useState('');
  const inFlightRef = useRef(false);

  const loadWatches = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    try {
      const data = await fetchActivityWatches();
      setWatches(data.watches || []);
      setSources(data.sources || null);
      setCoverage(data.coverage || '');
      setError('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load activity watches.');
    } finally {
      inFlightRef.current = false;
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadWatches();
    const interval = setInterval(() => {
      if (typeof document === 'undefined' || !document.hidden) {
        void loadWatches();
      }
    }, 15000);

    let cancelled = false;
    let controller: AbortController | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;

    const connectEvents = async () => {
      if (cancelled) return;
      controller = new AbortController();
      try {
        const res = await apiFetch('/v1/tasks/events', { signal: controller.signal });
        if (!res.ok || !res.body) throw new Error('SSE unavailable');
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        while (!cancelled) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const frames = buffer.split('\n\n');
          buffer = frames.pop() ?? '';
          for (const frame of frames) {
            let eventName = '';
            for (const line of frame.split('\n')) {
              if (line.startsWith('event:')) eventName = line.slice(6).trim();
            }
            if (eventName === 'tasks_updated') {
              void loadWatches();
            }
          }
        }
      } catch {
        // Retry cleanly on disconnect
      }
      if (!cancelled) {
        retryTimer = setTimeout(() => {
          void connectEvents();
        }, 8000);
      }
    };

    void connectEvents();
    return () => {
      cancelled = true;
      clearInterval(interval);
      controller?.abort();
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, [loadWatches]);

  const handleAddWatch = async (group: TrackingSourceGroupId) => {
    const raw = (addTargets[group] || '').trim();
    if (!raw || busyKey) return;
    const kind: WatchKind =
      group === 'youtube'
        ? 'youtube'
        : group === 'telegram'
          ? telegramKind
          : group === 'whatsapp'
            ? 'whatsapp_sender'
            : 'instagram_sender';
    setBusyKey(`add:${group}`);
    setError('');
    try {
      await createActivityWatch(kind, raw);
      setAddTargets((prev) => ({ ...prev, [group]: '' }));
      await loadWatches();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save target.');
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleWatch = async (watch: ActivityWatch, nextActive: boolean) => {
    if (busyKey) return;
    setBusyKey(`watch:${watch.id}`);
    setError('');
    try {
      const { watch: updated } = await setActivityWatchPaused(watch.id, !nextActive);
      setWatches((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update watch state.');
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleGroup = async (group: TrackingSourceGroupId, nextActive: boolean) => {
    if (busyKey) return;
    setBusyKey(`group:${group}`);
    setError('');
    try {
      await setActivityWatchesBulkPaused(!nextActive, SOURCE_META[group].kinds);
      await loadWatches();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update source group.');
    } finally {
      setBusyKey(null);
    }
  };

  const handleRemoveWatch = async (watch: ActivityWatch) => {
    if (busyKey) return;
    setBusyKey(`watch:${watch.id}`);
    setError('');
    try {
      await deleteActivityWatch(watch.id);
      setWatches((prev) => prev.filter((item) => item.id !== watch.id));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to remove watch.');
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleBriefingSource = async (source: 'email' | 'calendar', enabled: boolean) => {
    if (busyKey) return;
    setBusyKey(`briefing:${source}`);
    setError('');
    try {
      const res = await setBriefingSourceEnabled(source, enabled);
      setSources(res.sources);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update briefing preference.');
    } finally {
      setBusyKey(null);
    }
  };

  const handleSubmitImport = async () => {
    if (!importText.trim() || busyKey) return;
    setBusyKey('import:youtube');
    setImportError('');
    setImportResult(null);
    try {
      const res = await importYouTubeWatchSubscriptions(importText);
      setImportResult(res);
      setImportText('');
      await loadWatches();
    } catch (err) {
      setImportError(err instanceof Error ? err.message : 'Failed to import subscriptions.');
    } finally {
      setBusyKey(null);
    }
  };

  const handleImportFile = async (file: File) => {
    if (busyKey) return;
    setImportError('');
    setImportResult(null);
    if (file.size > 2 * 1024 * 1024) {
      setImportError('Choose a subscriptions file smaller than 2 MB.');
      return;
    }
    setBusyKey('read:youtube');
    try {
      const contents = await file.text();
      if (!contents.trim()) {
        setImportError('This subscriptions file is empty.');
        return;
      }
      setImportText(contents);
    } catch {
      setImportError('Could not read this file. Choose it again or paste the export text.');
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <ActivityTrackingView
      watches={watches}
      sources={sources}
      loading={loading}
      error={error}
      busyKey={busyKey}
      youtubeFilter={youtubeFilter}
      onYoutubeFilterChange={setYoutubeFilter}
      addTargets={addTargets}
      telegramKind={telegramKind}
      onAddTargetChange={(group, value) => setAddTargets((prev) => ({ ...prev, [group]: value }))}
      onTelegramKindChange={setTelegramKind}
      onAddWatch={(group) => void handleAddWatch(group)}
      onToggleWatch={(watch, nextActive) => void handleToggleWatch(watch, nextActive)}
      onToggleGroup={(group, nextActive) => void handleToggleGroup(group, nextActive)}
      onRemoveWatch={(watch) => void handleRemoveWatch(watch)}
      onToggleBriefingSource={(source, enabled) => void handleToggleBriefingSource(source, enabled)}
      onRefresh={() => void loadWatches()}
      importOpen={importOpen}
      onToggleImport={() => setImportOpen((o) => !o)}
      importText={importText}
      onImportTextChange={setImportText}
      onImportFile={(file) => void handleImportFile(file)}
      onSubmitImport={() => void handleSubmitImport()}
      importResult={importResult}
      importError={importError}
      coverage={coverage}
    />
  );
}
