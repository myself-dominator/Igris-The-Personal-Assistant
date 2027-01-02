import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Bell,
  CalendarClock,
  Check,
  CheckCircle,
  ChevronDown,
  ChevronUp,
  Clock,
  ExternalLink,
  Plus,
  Trash2,
  Volume2,
  X,
  XCircle,
} from 'lucide-react';
import { toast } from 'sonner';
import { useSearchParams } from 'react-router';
import { stopIdleCheckIn, useIdleCheckIn } from '../hooks/useIdleCheckIn';
import {
  acknowledgeAllPersonalNotifications,
  acknowledgePersonalNotification,
  apiFetch,
  approveAction,
  claimPersonalSpeech,
  completePersonalTask,
  createPersonalTask,
  denyAction,
  fetchPendingApprovals,
  fetchPersonalNotifications,
  fetchPersonalTasks,
  isTauri,
  reportPersonalSpeech,
  requestPermanentDeleteTask,
  saveBriefingSchedule,
  setDesktopAlertsEnabled,
} from '../lib/api';
import type {
  PendingApproval,
  PersonalChannelsStatus,
  PersonalNotification,
  PersonalTask,
} from '../lib/api';
import {
  extractValidatedSourceUrl,
  formatBriefingSlotHint,
  loadDismissedNotificationIds,
  normalizeBriefingTimes,
  openValidatedSourceUrl,
  partitionNotifications,
  saveDismissedNotificationIds,
} from '../lib/notification-inbox';
import { useAppStore } from '../lib/store';
import { getTtsClientId, useTtsStore } from '../lib/tts';
import { TIER_STYLES, timeAgo } from './ApprovalBell';

interface BackgroundJobItem {
  id: string;
  kind: string;
  title: string;
  status: string;
  message: string;
  created_at: string;
}

const DEFAULT_SCHEDULE = {
  enabled: true,
  times: ['13:00', '21:00'],
  timezone: 'IST' as const,
};

export function PersonalNotifications() {
  useIdleCheckIn();
  const [params, setParams] = useSearchParams();
  const requestedId = params.get('notification');
  const notificationId =
    requestedId && /^(?:[0-9a-f]{12}|[0-9a-f]{32})$/.test(requestedId) ? requestedId : null;
  const isStreaming = useAppStore((s) => s.streamState.isStreaming);

  const [open, setOpen] = useState(false);
  const [view, setView] = useState<'inbox' | 'schedule'>('inbox');
  const [approvals, setApprovals] = useState<PendingApproval[]>([]);
  const [expandedApproval, setExpandedApproval] = useState<Record<string, boolean>>({});
  const [processingApproval, setProcessingApproval] = useState<Record<string, boolean>>({});
  const [tasks, setTasks] = useState<PersonalTask[]>([]);
  const [deletedTasks, setDeletedTasks] = useState<PersonalTask[]>([]);
  const [showDeleted, setShowDeleted] = useState(false);
  const [notifications, setNotifications] = useState<PersonalNotification[]>([]);
  const [detail, setDetail] = useState<PersonalNotification | null>(null);
  const [detailError, setDetailError] = useState('');
  const [olderNotifications, setOlderNotifications] = useState<PersonalNotification[]>([]);
  const [latestCursor, setLatestCursor] = useState<string | null>(null);
  const [olderCursor, setOlderCursor] = useState<string | null | undefined>();
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [dismissedIds, setDismissedIds] = useState<Set<string>>(() => loadDismissedNotificationIds());
  const [jobs, setJobs] = useState<BackgroundJobItem[]>([]);
  const [nextBriefing, setNextBriefing] = useState<string>('');
  const [schedule, setSchedule] = useState(DEFAULT_SCHEDULE);
  const [newSlotTime, setNewSlotTime] = useState('09:00');
  const [scheduleStatus, setScheduleStatus] = useState('');
  const [savingSchedule, setSavingSchedule] = useState(false);
  const [channels, setChannels] = useState<PersonalChannelsStatus | null>(null);
  const [updatingDesktopAlerts, setUpdatingDesktopAlerts] = useState(false);
  const [newTitle, setNewTitle] = useState('');
  const [newRemindAt, setNewRemindAt] = useState('');
  const [daily, setDaily] = useState(false);
  const [busy, setBusy] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const prevApprovalCountRef = useRef(0);

  const openNotification = useCallback(
    (id: string) => {
      setParams(
        (current) => {
          const next = new URLSearchParams(current);
          next.set('notification', id);
          return next;
        },
        { replace: true },
      );
      setView('inbox');
      setOpen(true);
    },
    [setParams],
  );

  useEffect(() => {
    if (!isTauri()) return;
    let disposed = false;
    let unlisten: (() => void) | undefined;
    void Promise.all([import('@tauri-apps/api/core'), import('@tauri-apps/api/event')])
      .then(async ([{ invoke }, { listen }]) => {
        if (disposed) return;
        unlisten = await listen('igris-notification', () => {
          void invoke<string | null>('take_notification_target')
            .then((id) => {
              if (!disposed && id) openNotification(id);
            })
            .catch(() => {});
        });
        if (disposed) {
          unlisten();
          return;
        }
        const id = await invoke<string | null>('take_notification_target');
        if (!disposed && id) openNotification(id);
      })
      .catch(() => {});
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, [openNotification]);

  const loadApprovals = useCallback(async () => {
    try {
      const next = await fetchPendingApprovals();
      if (isStreaming && next.length > prevApprovalCountRef.current) {
        setView('inbox');
        setOpen(true);
      }
      prevApprovalCountRef.current = next.length;
      setApprovals(next);
    } catch {
      // backend may be starting
    }
  }, [isStreaming]);

  const loadAll = useCallback(async () => {
    try {
      const [taskData, notifData, jobsResp] = await Promise.all([
        fetchPersonalTasks(true),
        fetchPersonalNotifications(20),
        apiFetch('/v1/tasks/jobs?limit=8')
          .then((r) => (r.ok ? r.json() : { jobs: [] }))
          .catch(() => ({ jobs: [] })),
      ]);
      setTasks(taskData.tasks || []);
      setDeletedTasks(taskData.deleted_tasks || []);
      setNextBriefing(taskData.next_briefing_ist || notifData.next_briefing_ist || '');
      const nextSchedule = taskData.briefing_schedule || notifData.briefing_schedule;
      if (nextSchedule) setSchedule({ ...DEFAULT_SCHEDULE, ...nextSchedule });
      setChannels(taskData.channels || notifData.channels || null);
      setNotifications(notifData.notifications || []);
      setLatestCursor(notifData.next_cursor);
      setJobs((jobsResp as { jobs?: BackgroundJobItem[] }).jobs || []);
    } catch {
      // backend may be starting
    }
    await loadApprovals();
  }, [loadApprovals]);

  useEffect(() => {
    const id = setInterval(() => void loadApprovals(), isStreaming ? 1500 : 10000);
    return () => clearInterval(id);
  }, [isStreaming, loadApprovals]);

  const speakNotification = useCallback(async (notif: PersonalNotification, manual = false) => {
    const { voiceOutputEnabled, voiceAutoplay } = useAppStore.getState().settings;
    if (!manual && !voiceOutputEnabled && !voiceAutoplay) return;
    stopIdleCheckIn();
    const tts = useTtsStore.getState();
    if (!tts.available) await tts.ensureHealth();
    if (useTtsStore.getState().available !== true || useTtsStore.getState().state !== 'idle') {
      if (manual) toast.info('Voice is unavailable or already playing.');
      return;
    }
    try {
      const playback = await claimPersonalSpeech(notif.id, manual, getTtsClientId());
      if (!playback) {
        if (manual) toast.info('No speech is ready for this notification.');
        return;
      }
      try {
        for (const item of playback.items) {
          const ttsNow = useTtsStore.getState();
          if (ttsNow.state !== 'idle') break;
          const heard = await new Promise<boolean>((resolve) => {
            void ttsNow.speak(`notif-${notif.id}`, item.text, {
              voiceId: playback.voice_id,
              personal: true,
              owner: 'notification',
              leaseToken: playback.token,
              onComplete: resolve,
            });
          });
          if (!heard) break;
          await reportPersonalSpeech(playback.token, item.key);
        }
      } finally {
        await reportPersonalSpeech(playback.token);
      }
    } catch {
      if (manual) toast.error('Could not play the notification.');
    }
  }, []);

  useEffect(() => {
    void loadAll();
    window.addEventListener('igris-shared-change', loadAll);
    const refreshTimer = setInterval(() => void loadAll(), 30000);
    let cancelled = false;
    let controller: AbortController | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;

    const connectStream = async () => {
      if (cancelled) return;
      controller = new AbortController();
      try {
        const res = await apiFetch('/v1/tasks/events', { signal: controller.signal });
        if (!res.ok || !res.body) throw new Error('SSE unavailable');
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buf = '';
        while (!cancelled) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          const frames = buf.split('\n\n');
          buf = frames.pop() ?? '';
          for (const frame of frames) {
            let eventName = 'message';
            let dataStr = '';
            for (const line of frame.split('\n')) {
              if (line.startsWith('event:')) eventName = line.slice(6).trim();
              else if (line.startsWith('data:')) dataStr += line.slice(5).trim();
            }
            if (eventName === 'tasks_updated' || eventName === 'job_updated') {
              window.dispatchEvent(new Event('igris-activity'));
            }
            if (eventName === 'tasks_updated') {
              void loadAll();
            } else if (eventName === 'chat_history_changed' || eventName === 'history_updated') {
              window.dispatchEvent(new Event('igris-history-updated'));
            } else if (eventName === 'job_updated' && dataStr) {
              try {
                const job = JSON.parse(dataStr) as BackgroundJobItem;
                setJobs((prev) => [job, ...prev.filter((j) => j.id !== job.id)].slice(0, 8));
              } catch {
                void loadAll();
              }
            } else if (eventName === 'personal_notification' && dataStr) {
              try {
                const notif = JSON.parse(dataStr) as PersonalNotification;
                setNotifications((prev) =>
                  [notif, ...prev.filter((n) => n.id !== notif.id)].slice(0, 20),
                );
                const native = notif.channels.windows_toast as { status?: string } | undefined;
                if (
                  document.visibilityState === 'visible' &&
                  native?.status !== 'delivered_native'
                ) {
                  toast.info(notif.title, {
                    description: notif.body.slice(0, 160),
                    duration: 8000,
                    action: { label: 'Open', onClick: () => openNotification(notif.id) },
                  });
                }
                void loadAll();
              } catch {
                // ignore malformed SSE payload
              }
            }
          }
        }
      } catch {
        // Reconnect cleanly after backoff if server restarts
      }
      if (!cancelled) {
        retryTimer = setTimeout(() => {
          void connectStream();
        }, 8000);
      }
    };

    void connectStream();
    return () => {
      cancelled = true;
      window.removeEventListener('igris-shared-change', loadAll);
      clearInterval(refreshTimer);
      controller?.abort();
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, [loadAll, openNotification]);

  useEffect(() => {
    if (!open) return;
    const handler = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, [open]);

  const handleApprove = async (id: string) => {
    setProcessingApproval((p) => ({ ...p, [id]: true }));
    try {
      await approveAction(id);
      setApprovals((prev) => prev.filter((a) => a.id !== id));
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Could not approve the requested action.');
    } finally {
      setProcessingApproval((p) => ({ ...p, [id]: false }));
    }
  };

  const handleDeny = async (id: string) => {
    setProcessingApproval((p) => ({ ...p, [id]: true }));
    try {
      await denyAction(id);
      setApprovals((prev) => prev.filter((a) => a.id !== id));
    } catch {
      toast.error('Could not deny the requested action.');
    } finally {
      setProcessingApproval((p) => ({ ...p, [id]: false }));
    }
  };

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTitle.trim() || busy) return;
    setBusy(true);
    try {
      await createPersonalTask({
        title: newTitle.trim(),
        remind_at: daily ? undefined : newRemindAt.trim() || undefined,
        remind_daily_at: daily ? newRemindAt : undefined,
      });
      setNewTitle('');
      setNewRemindAt('');
      setDaily(false);
      await loadAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to save task');
    } finally {
      setBusy(false);
    }
  };

  const handleDone = async (taskId: string) => {
    setBusy(true);
    try {
      await completePersonalTask(taskId);
      await loadAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to complete task');
    } finally {
      setBusy(false);
    }
  };

  const handleRequestPurge = async (task: PersonalTask) => {
    setBusy(true);
    try {
      await requestPermanentDeleteTask(task.id);
      toast.info(`Approval requested to permanently purge "${task.title}"`, {
        description: 'Open the bell above to confirm or deny.',
      });
      await loadApprovals();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to request purge confirmation');
    } finally {
      setBusy(false);
    }
  };

  const handleAck = useCallback(async (notifId: string) => {
    try {
      await acknowledgePersonalNotification(notifId);
      const seen = (n: PersonalNotification) =>
        n.id === notifId ? { ...n, acknowledged: true } : n;
      setNotifications((prev) => prev.map(seen));
      setOlderNotifications((prev) => prev.map(seen));
      setDetail((prev) => (prev ? seen(prev) : prev));
    } catch {
      toast.error('Could not mark the update as seen.');
    }
  }, []);

  const handleAckAll = async () => {
    try {
      await acknowledgeAllPersonalNotifications();
      const markSeen = (n: PersonalNotification) => ({ ...n, acknowledged: true });
      setNotifications((prev) => prev.map(markSeen));
      setOlderNotifications((prev) => prev.map(markSeen));
      setDetail((prev) => (prev ? markSeen(prev) : prev));
    } catch {
      toast.error('Could not mark all notifications as seen.');
    }
  };

  const handleOpenSource = async (notif: PersonalNotification) => {
    if (!notif.acknowledged) {
      await handleAck(notif.id);
    }
    const sourceUrl = extractValidatedSourceUrl(notif);
    if (sourceUrl) {
      const opened = await openValidatedSourceUrl(sourceUrl);
      if (opened) {
        toast.info('Opened source link.');
        return;
      }
    }
    openNotification(notif.id);
  };

  const handleDismissSeen = (notifId: string) => {
    setDismissedIds((prev) => {
      const next = new Set(prev);
      next.add(notifId);
      saveDismissedNotificationIds(next);
      return next;
    });
  };

  const persistSchedule = async (next: { enabled: boolean; times: string[] }) => {
    const normalized = normalizeBriefingTimes(next.times);
    if (normalized.length === 0) {
      setScheduleStatus('Keep at least one daily briefing time.');
      return;
    }
    const previous = schedule;
    setSchedule({ ...DEFAULT_SCHEDULE, enabled: next.enabled, times: normalized });
    setSavingSchedule(true);
    setScheduleStatus('Saving schedule…');
    try {
      const saved = await saveBriefingSchedule({
        enabled: next.enabled,
        times: normalized,
      });
      setSchedule({
        enabled: saved.enabled,
        times: saved.times,
        timezone: saved.timezone,
      });
      setNextBriefing(saved.next_briefing_ist);
      setScheduleStatus('Schedule saved.');
    } catch (err) {
      setSchedule(previous);
      setScheduleStatus(err instanceof Error ? err.message : 'Could not save schedule.');
    } finally {
      setSavingSchedule(false);
    }
  };

  const handleToggleDesktopAlerts = async () => {
    if (!channels || updatingDesktopAlerts) return;
    const currentEnabled = channels.windows_toast.user_enabled ?? channels.windows_toast.enabled;
    const targetEnabled = !currentEnabled;
    setUpdatingDesktopAlerts(true);
    try {
      const updated = await setDesktopAlertsEnabled(targetEnabled);
      setChannels(updated.channels);
    } catch {
      toast.error('Could not update desktop alerts setting.');
    } finally {
      setUpdatingDesktopAlerts(false);
    }
  };

  useEffect(() => {
    setDetail(null);
    setDetailError('');
    if (!notificationId) return;
    setView('inbox');
    setOpen(true);
    const controller = new AbortController();
    let retry: ReturnType<typeof setTimeout> | undefined;
    async function load(attempt = 0) {
      try {
        const response = await apiFetch(`/v1/tasks/notifications/${notificationId}`, {
          signal: controller.signal,
        });
        if (response.status === 404) {
          setDetailError('This notification could not be found.');
          return;
        }
        if (!response.ok) throw new Error('Notification unavailable');
        const notification = (await response.json()) as PersonalNotification;
        if (controller.signal.aborted) return;
        setDetail(notification);
        if (!notification.acknowledged) await handleAck(notification.id);
      } catch {
        if (controller.signal.aborted) return;
        if (attempt < 5) retry = setTimeout(() => void load(attempt + 1), 2500);
        else setDetailError('Igris could not load this notification.');
      }
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(retry);
    };
  }, [handleAck, notificationId]);

  const cursor = olderCursor === undefined ? latestCursor : olderCursor;
  async function loadOlder() {
    if (!cursor || loadingOlder) return;
    setLoadingOlder(true);
    try {
      const page = await fetchPersonalNotifications(20, cursor);
      setOlderNotifications((previous) => [...previous, ...page.notifications]);
      setOlderCursor(page.next_cursor);
    } catch {
      toast.error('Could not load older notifications.');
    } finally {
      setLoadingOlder(false);
    }
  }

  async function markImportant(id: string) {
    try {
      const response = await apiFetch(`/v1/tasks/notifications/${encodeURIComponent(id)}/important`, {
        method: 'POST',
        headers: { 'X-Igris-Client': isTauri() ? 'desktop' : 'web' },
      });
      if (!response.ok) throw new Error('Could not mark notification as important');
      const mark = (n: PersonalNotification) =>
        n.id === id ? { ...n, channels: { ...n.channels, important: true } } : n;
      setNotifications((previous) => previous.map(mark));
      setOlderNotifications((previous) => previous.map(mark));
    } catch {
      toast.error('Could not mark the notification as important.');
    }
  }

  const { unread, seen } = partitionNotifications(
    [...olderNotifications, ...notifications],
    dismissedIds,
  );
  const unreadCount = unread.length;
  const badgeCount = approvals.length + unreadCount;
  const desktopToggleOn = channels?.windows_toast.user_enabled ?? channels?.windows_toast.enabled ?? false;

  const renderNotificationRow = (n: PersonalNotification, isSeen: boolean) => {
    const hasSourceLink = extractValidatedSourceUrl(n) !== null;
    return (
      <div
        key={n.id}
        className="p-2 rounded-lg text-xs"
        style={{
          background: 'var(--color-bg-primary)',
          opacity: isSeen ? 0.72 : 1,
        }}
      >
        <div className="flex items-start justify-between gap-2">
          <button
            type="button"
            onClick={() => void handleOpenSource(n)}
            className="cursor-pointer text-left font-semibold hover:underline inline-flex items-center gap-1 min-w-0"
            style={{ color: 'var(--color-text)' }}
            aria-label={
              hasSourceLink
                ? `Open source for ${n.title}`
                : `View details for ${n.title}`
            }
          >
            <span className="truncate">{n.title}</span>
            {hasSourceLink && <ExternalLink size={10} className="shrink-0 opacity-70" />}
          </button>
          <div className="flex items-center gap-1.5 shrink-0">
            {n.followup_at && !n.acknowledged && (
              <span className="text-[10px]">Follow-up sent</span>
            )}
            <button
              type="button"
              onClick={() => void speakNotification(n, true)}
              className="p-1 rounded cursor-pointer"
              title="Speak aloud"
              aria-label={`Speak ${n.title}`}
              style={{ color: 'var(--color-text-secondary)' }}
            >
              <Volume2 size={12} />
            </button>
            {!isSeen ? (
              <button
                type="button"
                onClick={() => void handleAck(n.id)}
                className="text-[10px] underline cursor-pointer"
                style={{ color: 'var(--color-accent)' }}
              >
                Mark seen
              </button>
            ) : (
              <button
                type="button"
                onClick={() => handleDismissSeen(n.id)}
                className="p-1 rounded cursor-pointer"
                title="Dismiss from list"
                aria-label={`Dismiss ${n.title}`}
                style={{ color: 'var(--color-text-secondary)' }}
              >
                <X size={11} />
              </button>
            )}
          </div>
        </div>
        <p
          className="text-[11px] whitespace-pre-wrap break-words mt-1"
          style={{ color: 'var(--color-text-secondary)' }}
        >
          {n.body}
        </p>
        <div
          className="mt-1 flex items-center gap-2 text-[10px]"
          style={{ color: 'var(--color-text-secondary)' }}
        >
          <span>{String(n.channels.source_app || 'Igris')}</span>
          {n.channels.important ? (
            <span>Important</span>
          ) : (
            !n.acknowledged && (
              <button
                type="button"
                onClick={() => void markImportant(n.id)}
                className="underline cursor-pointer"
              >
                Mark important
              </button>
            )
          )}
        </div>
      </div>
    );
  };

  return (
    <div ref={containerRef} className="relative z-40">
      <button
        type="button"
        onClick={() => {
          setOpen((o) => !o);
          if (!open) void loadAll();
        }}
        className="relative p-2 rounded-lg transition-colors cursor-pointer"
        title="Notifications, Approvals, Tasks & Briefings"
        aria-label={
          badgeCount > 0
            ? `Notifications and approvals (${badgeCount} pending)`
            : 'Notifications and approvals'
        }
        style={{
          color: badgeCount > 0 ? 'var(--color-text)' : 'var(--color-text-secondary)',
          background: open
            ? 'var(--color-bg-tertiary)'
            : approvals.length > 0
              ? 'color-mix(in srgb, var(--color-error) 8%, transparent)'
              : 'transparent',
        }}
      >
        <Bell size={17} />
        {badgeCount > 0 && (
          <span
            className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 flex items-center justify-center rounded-full text-[10px] font-bold px-1 leading-none"
            style={{
              background: approvals.length > 0 ? 'var(--color-error)' : 'var(--color-accent)',
              color: '#fff',
            }}
          >
            {badgeCount > 99 ? '99+' : badgeCount}
          </span>
        )}
      </button>

      {open && (
        <div
          className="fixed sm:absolute top-12 sm:top-full left-2 right-2 sm:left-auto sm:right-0 sm:mt-1 sm:w-[390px] max-w-[calc(100vw-1rem)] max-h-[calc(100dvh-4.5rem)] sm:max-h-[min(600px,calc(100dvh-4.5rem))] rounded-xl shadow-2xl overflow-hidden flex flex-col z-50"
          style={{
            background: 'var(--color-bg-secondary)',
            border: '1px solid var(--color-border)',
          }}
        >
          <div
            className="flex items-center justify-between gap-2 px-4 py-3 shrink-0"
            style={{ borderBottom: '1px solid var(--color-border)' }}
          >
            <div className="flex items-center gap-2 min-w-0">
              <Bell size={13} style={{ color: 'var(--color-accent)' }} />
              <span className="text-sm font-semibold truncate" style={{ color: 'var(--color-text)' }}>
                {view === 'schedule' ? 'Briefing Schedule' : 'Notifications'}
              </span>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              {view === 'inbox' && unreadCount > 0 && (
                <button
                  type="button"
                  onClick={() => void handleAckAll()}
                  className="text-[11px] underline cursor-pointer"
                  style={{ color: 'var(--color-accent)' }}
                >
                  Mark all read
                </button>
              )}
              <button
                type="button"
                onClick={() => {
                  setScheduleStatus('');
                  setView((v) => (v === 'schedule' ? 'inbox' : 'schedule'));
                }}
                className="inline-flex items-center gap-1 text-[11px] underline cursor-pointer"
                style={{ color: 'var(--color-text-secondary)' }}
                title="Edit daily briefing schedule"
              >
                <CalendarClock size={11} />
                {view === 'schedule'
                  ? 'Back to inbox'
                  : `Next: ${nextBriefing || '1:00 PM IST'}`}
              </button>
            </div>
          </div>

          {view === 'schedule' ? (
            <div className="p-4 space-y-3 overflow-y-auto flex-1 text-xs">
              <label className="flex items-center justify-between gap-3">
                <span className="font-medium" style={{ color: 'var(--color-text)' }}>
                  Scheduled daily briefings
                </span>
                <input
                  type="checkbox"
                  checked={schedule.enabled}
                  disabled={savingSchedule}
                  onChange={(e) =>
                    void persistSchedule({ enabled: e.target.checked, times: schedule.times })
                  }
                />
              </label>

              <p className="text-[11px]" style={{ color: 'var(--color-text-secondary)' }}>
                Times are saved in IST. Effective local times are shown beside each slot.
              </p>

              <div className="space-y-2">
                {schedule.times.map((slot, index) => (
                  <div
                    key={`${slot}-${index}`}
                    className="flex items-center justify-between gap-2 p-2 rounded-lg"
                    style={{ background: 'var(--color-bg-primary)' }}
                  >
                    <div className="flex flex-col gap-0.5 min-w-0">
                      <input
                        type="time"
                        aria-label={`Briefing time ${index + 1} in IST`}
                        value={slot}
                        disabled={savingSchedule}
                        onChange={(e) => {
                          const updated = [...schedule.times];
                          updated[index] = e.target.value;
                          void persistSchedule({ enabled: schedule.enabled, times: updated });
                        }}
                        className="text-xs px-2 py-1 rounded outline-none"
                        style={{
                          background: 'var(--color-bg-secondary)',
                          color: 'var(--color-text)',
                          border: '1px solid var(--color-border)',
                        }}
                      />
                      <span
                        className="text-[10px]"
                        style={{ color: 'var(--color-text-secondary)' }}
                      >
                        {formatBriefingSlotHint(slot)}
                      </span>
                    </div>
                    <button
                      type="button"
                      disabled={savingSchedule || schedule.times.length <= 1}
                      onClick={() => {
                        const remaining = schedule.times.filter((_, idx) => idx !== index);
                        void persistSchedule({ enabled: schedule.enabled, times: remaining });
                      }}
                      className="p-1.5 rounded cursor-pointer disabled:opacity-40"
                      aria-label={`Remove briefing time ${slot}`}
                      style={{ color: 'var(--color-error)' }}
                    >
                      <Trash2 size={12} />
                    </button>
                  </div>
                ))}
              </div>

              {schedule.times.length < 6 && (
                <div className="flex items-center gap-2 pt-1">
                  <input
                    type="time"
                    aria-label="New briefing time in IST"
                    value={newSlotTime}
                    disabled={savingSchedule}
                    onChange={(e) => setNewSlotTime(e.target.value)}
                    className="text-xs px-2 py-1 rounded outline-none"
                    style={{
                      background: 'var(--color-bg-primary)',
                      color: 'var(--color-text)',
                      border: '1px solid var(--color-border)',
                    }}
                  />
                  <button
                    type="button"
                    disabled={savingSchedule || !newSlotTime}
                    onClick={() =>
                      void persistSchedule({
                        enabled: schedule.enabled,
                        times: [...schedule.times, newSlotTime],
                      })
                    }
                    className="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded-lg cursor-pointer disabled:opacity-50"
                    style={{ background: 'var(--color-accent)', color: '#fff' }}
                  >
                    <Plus size={12} />
                    Add time
                  </button>
                </div>
              )}

              <p
                role="status"
                className="text-[11px]"
                style={{ color: 'var(--color-text-secondary)' }}
              >
                {scheduleStatus || `Next scheduled briefing: ${nextBriefing || 'Paused'}`}
              </p>
            </div>
          ) : (
            <div
              className="overflow-y-auto flex-1 divide-y"
              style={{ borderColor: 'var(--color-border)' }}
            >
              {notificationId && (
                <div
                  className="mx-3 mt-3 max-h-48 shrink-0 overflow-auto rounded-lg border p-3 text-xs"
                  role="region"
                  aria-label="Opened notification"
                >
                  <div className="flex justify-between gap-2">
                    <strong>{detail?.title || detailError || 'Loading notification…'}</strong>
                    <button
                      type="button"
                      className="underline cursor-pointer"
                      onClick={() =>
                        setParams(
                          (current) => {
                            const next = new URLSearchParams(current);
                            next.delete('notification');
                            return next;
                          },
                          { replace: true },
                        )
                      }
                    >
                      Back to list
                    </button>
                  </div>
                  {detail && (
                    <>
                      <p className="mt-1 text-[11px]">
                        {String(detail.channels.source_app || 'Igris')}
                      </p>
                      <p className="mt-2 whitespace-pre-wrap break-words">{detail.body}</p>
                    </>
                  )}
                </div>
              )}

              {approvals.length > 0 && (
                <section aria-label="Pending approvals" className="px-4 py-2.5">
                  <div className="flex items-center justify-between mb-1.5">
                    <span
                      className="text-[11px] font-semibold uppercase tracking-wide"
                      style={{ color: 'var(--color-error)' }}
                    >
                      Pending Approvals ({approvals.length})
                    </span>
                  </div>
                  <div className="space-y-2">
                    {approvals.map((action) => {
                      const tier = TIER_STYLES[action.tier] ?? TIER_STYLES.medium;
                      const isExpanded = !!expandedApproval[action.id];
                      const isLoading = !!processingApproval[action.id];
                      const hasPayload = Object.keys(action.payload ?? {}).length > 0;
                      return (
                        <div
                          key={action.id}
                          className="p-2.5 rounded-lg text-xs"
                          style={{ background: 'var(--color-bg-primary)' }}
                        >
                          <div className="flex items-center justify-between gap-2 mb-1">
                            <span
                              className="text-[11px] font-mono font-semibold truncate"
                              style={{ color: 'var(--color-accent)' }}
                            >
                              {action.action_type}
                            </span>
                            <div className="flex items-center gap-1.5 shrink-0">
                              <span
                                className="text-[10px] font-semibold uppercase tracking-wider px-1.5 py-0.5 rounded"
                                style={{ background: tier.bg, color: tier.color }}
                              >
                                {tier.label}
                              </span>
                              <span
                                className="text-[10px] flex items-center gap-0.5"
                                style={{ color: 'var(--color-text-secondary)' }}
                              >
                                <Clock size={9} />
                                {timeAgo(action.created_at)}
                              </span>
                            </div>
                          </div>
                          <p
                            className="text-xs mb-2 leading-snug break-words"
                            style={{ color: 'var(--color-text)' }}
                          >
                            {action.description}
                          </p>
                          {hasPayload && (
                            <button
                              type="button"
                              className="flex items-center gap-1 text-[11px] mb-2 cursor-pointer"
                              style={{ color: 'var(--color-text-secondary)' }}
                              onClick={() =>
                                setExpandedApproval((e) => ({
                                  ...e,
                                  [action.id]: !e[action.id],
                                }))
                              }
                            >
                              {isExpanded ? <ChevronUp size={11} /> : <ChevronDown size={11} />}
                              {isExpanded ? 'Hide details' : 'View details'}
                            </button>
                          )}
                          {isExpanded && (
                            <pre
                              className="text-[10px] rounded-lg p-2 mb-2 overflow-x-auto"
                              style={{
                                background: 'var(--color-bg-tertiary)',
                                color: 'var(--color-text-secondary)',
                                fontFamily: 'monospace',
                                whiteSpace: 'pre-wrap',
                                wordBreak: 'break-all',
                              }}
                            >
                              {JSON.stringify(action.payload, null, 2)}
                            </pre>
                          )}
                          <div className="flex gap-2">
                            <button
                              type="button"
                              onClick={() => void handleApprove(action.id)}
                              disabled={isLoading}
                              className="flex-1 flex items-center justify-center gap-1.5 py-1.5 rounded-lg text-xs font-semibold cursor-pointer disabled:opacity-40"
                              style={{
                                background:
                                  'color-mix(in srgb, var(--color-success) 12%, transparent)',
                                color: 'var(--color-success)',
                                border:
                                  '1px solid color-mix(in srgb, var(--color-success) 22%, transparent)',
                              }}
                            >
                              <CheckCircle size={12} />
                              Approve
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleDeny(action.id)}
                              disabled={isLoading}
                              className="flex-1 flex items-center justify-center gap-1.5 py-1.5 rounded-lg text-xs font-semibold cursor-pointer disabled:opacity-40"
                              style={{
                                background:
                                  'color-mix(in srgb, var(--color-error) 12%, transparent)',
                                color: 'var(--color-error)',
                                border:
                                  '1px solid color-mix(in srgb, var(--color-error) 22%, transparent)',
                              }}
                            >
                              <XCircle size={12} />
                              Deny
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </section>
              )}

              <section aria-label="Alerts" className="px-4 py-2.5">
                <div className="text-[11px] font-semibold uppercase tracking-wide mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                  Unread Alerts ({unread.length})
                </div>
                {unread.length === 0 ? (
                  <p className="text-xs py-1" style={{ color: 'var(--color-text-secondary)' }}>
                    You&apos;re all caught up.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {unread.map((n) => renderNotificationRow(n, false))}
                  </div>
                )}

                {seen.length > 0 && (
                  <div className="mt-3 pt-2" style={{ borderTop: '1px dashed var(--color-border)' }}>
                    <div
                      className="text-[11px] font-semibold uppercase tracking-wide mb-1.5"
                      style={{ color: 'var(--color-text-secondary)' }}
                    >
                      Seen ({seen.length})
                    </div>
                    <div className="space-y-2">
                      {seen.map((n) => renderNotificationRow(n, true))}
                    </div>
                  </div>
                )}

                {cursor && (
                  <button
                    type="button"
                    onClick={() => void loadOlder()}
                    disabled={loadingOlder}
                    className="mt-2 text-xs underline cursor-pointer"
                  >
                    {loadingOlder ? 'Loading…' : 'Load older notifications'}
                  </button>
                )}
              </section>

              <section aria-label="Background tasks" className="px-4 py-2.5">
                <div className="flex items-center justify-between mb-1.5">
                  <span
                    className="text-[11px] font-semibold uppercase tracking-wide"
                    style={{ color: 'var(--color-text-secondary)' }}
                  >
                    Background Tasks ({tasks.length})
                  </span>
                  {deletedTasks.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setShowDeleted((s) => !s)}
                      className="text-[11px] underline cursor-pointer"
                      style={{ color: 'var(--color-text-secondary)' }}
                    >
                      {showDeleted ? 'Hide deleted' : `Deleted (${deletedTasks.length})`}
                    </button>
                  )}
                </div>

                <form onSubmit={handleAdd} className="mb-2 flex flex-col gap-2">
                  <input
                    type="text"
                    placeholder="New task or reminder..."
                    value={newTitle}
                    onChange={(e) => setNewTitle(e.target.value)}
                    className="w-full text-xs px-2.5 py-1.5 rounded-lg outline-none"
                    style={{
                      background: 'var(--color-bg-primary)',
                      color: 'var(--color-text)',
                      border: '1px solid var(--color-border)',
                    }}
                  />
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type={daily ? 'time' : 'text'}
                      aria-label={daily ? 'Daily reminder time in IST' : 'Reminder time in IST'}
                      required={daily}
                      placeholder="Time in IST (e.g. today 6 PM)"
                      value={newRemindAt}
                      onChange={(e) => setNewRemindAt(e.target.value)}
                      className="flex-1 min-w-[140px] text-xs px-2.5 py-1.5 rounded-lg outline-none"
                      style={{
                        background: 'var(--color-bg-primary)',
                        color: 'var(--color-text)',
                        border: '1px solid var(--color-border)',
                      }}
                    />
                    <label className="flex items-center gap-1 text-xs">
                      <input
                        type="checkbox"
                        checked={daily}
                        onChange={(e) => {
                          setDaily(e.target.checked);
                          setNewRemindAt('');
                        }}
                      />
                      Daily
                    </label>
                    <button
                      type="submit"
                      disabled={busy || !newTitle.trim()}
                      className="inline-flex items-center gap-1 text-xs px-2.5 py-1.5 rounded-lg cursor-pointer disabled:opacity-50"
                      style={{ background: 'var(--color-accent)', color: '#fff' }}
                    >
                      <Plus size={13} />
                      Add
                    </button>
                  </div>
                </form>

                {tasks.length === 0 ? (
                  <p className="text-xs py-1" style={{ color: 'var(--color-text-secondary)' }}>
                    No remaining tasks. Saved tasks persist if you delete chats.
                  </p>
                ) : (
                  <div className="space-y-1.5">
                    {tasks.map((task) => (
                      <div
                        key={task.id}
                        className="flex items-start justify-between gap-2 p-2 rounded-lg"
                        style={{ background: 'var(--color-bg-primary)' }}
                      >
                        <div className="min-w-0">
                          <div
                            className="text-xs font-medium break-words"
                            style={{ color: 'var(--color-text)' }}
                          >
                            {task.title}
                          </div>
                          {task.remind_at_ist && (
                            <div
                              className="flex items-center gap-1 text-[11px] mt-0.5"
                              style={{ color: 'var(--color-text-secondary)' }}
                            >
                              <Clock size={10} />
                              <span>{task.remind_at_ist}</span>
                            </div>
                          )}
                        </div>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleDone(task.id)}
                          className="shrink-0 inline-flex items-center gap-1 text-[11px] px-2 py-1 rounded cursor-pointer"
                          style={{
                            background:
                              'color-mix(in srgb, var(--color-accent) 14%, transparent)',
                            color: 'var(--color-accent)',
                          }}
                          title="Mark done (removes from active list without recovery)"
                        >
                          <Check size={11} />
                          Done
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                {showDeleted && deletedTasks.length > 0 && (
                  <div
                    className="mt-3 pt-2"
                    style={{ borderTop: '1px dashed var(--color-border)' }}
                  >
                    <div
                      className="text-[11px] mb-1.5"
                      style={{ color: 'var(--color-text-secondary)' }}
                    >
                      Deleted (retained; per-task approval required to purge)
                    </div>
                    <div className="space-y-1">
                      {deletedTasks.map((task) => (
                        <div
                          key={task.id}
                          className="flex items-center justify-between gap-2 px-2 py-1.5 rounded text-xs"
                          style={{ background: 'var(--color-bg-primary)', opacity: 0.78 }}
                        >
                          <span
                            className="truncate line-through"
                            style={{ color: 'var(--color-text-secondary)' }}
                          >
                            {task.title}
                          </span>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void handleRequestPurge(task)}
                            className="shrink-0 inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded cursor-pointer"
                            style={{ color: 'var(--color-error)' }}
                            title="Request permanent deletion approval"
                          >
                            <Trash2 size={10} />
                            Purge
                          </button>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </section>

              <section aria-label="Background jobs" className="px-4 py-2.5">
                <div
                  className="text-[11px] font-semibold uppercase tracking-wide mb-1.5"
                  style={{ color: 'var(--color-text-secondary)' }}
                >
                  Background Jobs ({jobs.length})
                </div>
                {jobs.length === 0 ? (
                  <p className="text-xs py-1" style={{ color: 'var(--color-text-secondary)' }}>
                    No recent background jobs.
                  </p>
                ) : (
                  <div className="space-y-1.5">
                    {jobs.slice(0, 5).map((job) => (
                      <div
                        key={job.id}
                        className="p-2 rounded-lg text-xs"
                        style={{ background: 'var(--color-bg-primary)' }}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span
                            className="font-semibold truncate"
                            style={{ color: 'var(--color-text)' }}
                          >
                            {job.title}
                          </span>
                          <div className="flex items-center gap-1.5 shrink-0">
                            <span
                              className="text-[10px] uppercase"
                              style={{ color: 'var(--color-text-secondary)' }}
                            >
                              {job.status}
                            </span>
                            {(job.status === 'queued' || job.status === 'running') && (
                              <button
                                type="button"
                                onClick={() => {
                                  void apiFetch(`/v1/tasks/jobs/${job.id}/cancel`, {
                                    method: 'POST',
                                    headers: {
                                      'X-Igris-Client': isTauri() ? 'desktop' : 'web',
                                    },
                                  }).then(() => void loadAll());
                                }}
                                className="text-[10px] underline cursor-pointer"
                                style={{ color: 'var(--color-error)' }}
                              >
                                Cancel
                              </button>
                            )}
                          </div>
                        </div>
                        <p
                          className="text-[11px] whitespace-pre-wrap mt-0.5"
                          style={{ color: 'var(--color-text-secondary)' }}
                        >
                          {job.message}
                        </p>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>
          )}

          {channels && (
            <div
              className="px-4 py-2 text-[11px] flex items-center justify-between gap-3 shrink-0"
              style={{
                borderTop: '1px solid var(--color-border)',
                color: 'var(--color-text-secondary)',
              }}
            >
              <button
                type="button"
                role="switch"
                aria-checked={desktopToggleOn}
                disabled={updatingDesktopAlerts}
                onClick={() => void handleToggleDesktopAlerts()}
                className="inline-flex items-center gap-2 cursor-pointer disabled:opacity-50"
                style={{ color: 'var(--color-text)' }}
              >
                <span
                  className="inline-flex h-4 w-7 items-center rounded-full p-0.5 transition-colors"
                  style={{
                    background: desktopToggleOn
                      ? 'var(--color-accent)'
                      : 'var(--color-bg-tertiary)',
                  }}
                >
                  <span
                    className="h-3 w-3 rounded-full bg-white transition-transform"
                    style={{
                      transform: desktopToggleOn ? 'translateX(12px)' : 'translateX(0)',
                    }}
                  />
                </span>
                <span>Desktop alerts</span>
              </button>
              <span className="text-[10px] font-medium">Igris</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
