import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, CheckSquare, Clock, Plus, Trash2, Volume2 } from 'lucide-react';
import { toast } from 'sonner';
import { useSearchParams } from 'react-router';
import { stopIdleCheckIn, useIdleCheckIn } from '../hooks/useIdleCheckIn';
import {
  acknowledgePersonalNotification,
  apiFetch,
  claimPersonalSpeech,
  completePersonalTask,
  createPersonalTask,
  fetchPersonalNotifications,
  fetchPersonalTasks,
  isTauri,
  requestPermanentDeleteTask,
  reportPersonalSpeech,
} from '../lib/api';
import type { PersonalChannelsStatus, PersonalNotification, PersonalTask } from '../lib/api';
import { useAppStore } from '../lib/store';
import { getTtsClientId, useTtsStore } from '../lib/tts';

interface BackgroundJobItem {
  id: string;
  kind: string;
  title: string;
  status: string;
  message: string;
  created_at: string;
}

export function PersonalNotifications() {
  useIdleCheckIn();
  const [params, setParams] = useSearchParams();
  const requestedId = params.get('notification');
  const notificationId = requestedId && /^(?:[0-9a-f]{12}|[0-9a-f]{32})$/.test(requestedId) ? requestedId : null;
  const [open, setOpen] = useState(false);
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
  const [jobs, setJobs] = useState<BackgroundJobItem[]>([]);
  const [nextBriefing, setNextBriefing] = useState<string>('');
  const [channels, setChannels] = useState<PersonalChannelsStatus | null>(null);
  const [newTitle, setNewTitle] = useState('');
  const [newRemindAt, setNewRemindAt] = useState('');
  const [daily, setDaily] = useState(false);
  const [busy, setBusy] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const openNotification = useCallback((id: string) => {
    setParams((current) => {
      const next = new URLSearchParams(current);
      next.set('notification', id);
      return next;
    }, { replace: true });
    setOpen(true);
  }, [setParams]);

  useEffect(() => {
    if (!isTauri()) return;
    let disposed = false;
    let unlisten: (() => void) | undefined;
    void Promise.all([import('@tauri-apps/api/core'), import('@tauri-apps/api/event')]).then(async ([{ invoke }, { listen }]) => {
      if (disposed) return;
      unlisten = await listen('igris-notification', () => {
        void invoke<string | null>('take_notification_target').then((id) => {
          if (!disposed && id) openNotification(id);
        }).catch(() => {});
      });
      if (disposed) { unlisten(); return; }
      const id = await invoke<string | null>('take_notification_target');
      if (!disposed && id) openNotification(id);
    }).catch(() => {});
    return () => { disposed = true; unlisten?.(); };
  }, [openNotification]);

  const loadAll = useCallback(async () => {
    try {
      const [taskData, notifData, jobsResp] = await Promise.all([
        fetchPersonalTasks(true),
        fetchPersonalNotifications(20),
        apiFetch('/v1/tasks/jobs?limit=8').then((r) => (r.ok ? r.json() : { jobs: [] })).catch(() => ({ jobs: [] })),
      ]);
      setTasks(taskData.tasks || []);
      setDeletedTasks(taskData.deleted_tasks || []);
      setNextBriefing(taskData.next_briefing_ist || notifData.next_briefing_ist || '');
      setChannels(taskData.channels || notifData.channels || null);
      setNotifications(notifData.notifications || []);
      setLatestCursor(notifData.next_cursor);
      setJobs((jobsResp as { jobs?: BackgroundJobItem[] }).jobs || []);
    } catch {
      // backend may be starting
    }
  }, []);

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
          const tts = useTtsStore.getState();
          if (tts.state !== 'idle') break;
          const heard = await new Promise<boolean>((resolve) => {
            void tts.speak(`notif-${notif.id}`, item.text, {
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
            if (eventName === 'chat_history_changed') {
              if (document.visibilityState === 'visible') {
                void useAppStore.getState().syncConversations();
              }
            } else if (eventName === 'tasks_updated') {
              void loadAll();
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
                setNotifications((prev) => [notif, ...prev.filter((n) => n.id !== notif.id)].slice(0, 20));
                const native = notif.channels.windows_toast as { status?: string } | undefined;
                if (document.visibilityState === 'visible' && native?.status !== 'delivered_native') {
                  toast.info(notif.title, {
                    description: notif.body.slice(0, 160), duration: 8000,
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
        description: 'Open the Approvals bell to confirm or deny.',
      });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to request purge confirmation');
    } finally {
      setBusy(false);
    }
  };

  const handleAck = useCallback(async (notifId: string) => {
    try {
      await acknowledgePersonalNotification(notifId);
      const seen = (n: PersonalNotification) => n.id === notifId ? { ...n, acknowledged: true } : n;
      setNotifications((prev) => prev.map(seen));
      setOlderNotifications((prev) => prev.map(seen));
      setDetail((prev) => prev ? seen(prev) : prev);
    } catch {
      toast.error('Could not mark the update as seen.');
    }
  }, []);

  useEffect(() => {
    setDetail(null);
    setDetailError('');
    if (!notificationId) return;
    setOpen(true);
    const controller = new AbortController();
    let retry: ReturnType<typeof setTimeout> | undefined;
    async function load(attempt = 0) {
      try {
        const response = await apiFetch(`/v1/tasks/notifications/${notificationId}`, { signal: controller.signal });
        if (response.status === 404) { setDetailError('This notification could not be found.'); return; }
        if (!response.ok) throw new Error('Notification unavailable');
        const notification = await response.json() as PersonalNotification;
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
    return () => { controller.abort(); clearTimeout(retry); };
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
        method: 'POST', headers: { 'X-Igris-Client': 'web' },
      });
      if (!response.ok) throw new Error('Could not mark notification as important');
      const mark = (n: PersonalNotification) => n.id === id ? { ...n, channels: { ...n.channels, important: true } } : n;
      setNotifications((previous) => previous.map(mark));
      setOlderNotifications((previous) => previous.map(mark));
    } catch {
      toast.error('Could not mark the notification as important.');
    }
  }

  const feed = [...new Map([...olderNotifications, ...notifications].map((n) => [n.id, n])).values()]
    .sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id));

  const unreadCount = notifications.filter((n) => !n.acknowledged).length;
  const badgeCount = tasks.length + unreadCount;

  return (
    <div ref={containerRef} className="relative z-40">
      <button
        onClick={() => {
          setOpen((o) => !o);
          if (!open) void loadAll();
        }}
        className="relative p-2 rounded-lg transition-colors cursor-pointer"
        title="Tasks, Reminders & Briefings (1 PM / 9 PM IST)"
        aria-label="Tasks and briefings"
        style={{
          color: badgeCount > 0 ? 'var(--color-text)' : 'var(--color-text-secondary)',
          background: open ? 'var(--color-bg-tertiary)' : 'transparent',
        }}
      >
        <CheckSquare size={17} />
        {tasks.length > 0 && (
          <span
            className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 flex items-center justify-center rounded-full text-[10px] font-bold px-1 leading-none"
            style={{ background: 'var(--color-accent)', color: '#fff' }}
          >
            {tasks.length > 99 ? '99+' : tasks.length}
          </span>
        )}
      </button>

      {open && (
        <div
          className="fixed sm:absolute top-12 sm:top-full left-2 right-2 sm:left-auto sm:right-0 sm:mt-1 sm:w-[370px] max-w-[calc(100vw-1rem)] max-h-[calc(100dvh-4.5rem)] sm:max-h-[min(540px,calc(100dvh-4.5rem))] rounded-xl shadow-2xl overflow-hidden flex flex-col z-50"
          style={{
            background: 'var(--color-bg-secondary)',
            border: '1px solid var(--color-border)',
          }}
        >
          <div
            className="flex items-center justify-between px-4 py-3 shrink-0"
            style={{ borderBottom: '1px solid var(--color-border)' }}
          >
            <div className="flex items-center gap-2">
              <CheckSquare size={13} style={{ color: 'var(--color-accent)' }} />
              <span className="text-sm font-semibold" style={{ color: 'var(--color-text)' }}>
                Tasks & Briefings
              </span>
            </div>
            {nextBriefing && (
              <span className="text-[11px]" style={{ color: 'var(--color-text-secondary)' }}>
                Next: {nextBriefing}
              </span>
            )}
          </div>

              {notificationId && (
                <div className="mx-3 mt-3 max-h-48 shrink-0 overflow-auto rounded-lg border p-3 text-xs" role="region" aria-label="Opened notification">
                  <div className="flex justify-between gap-2">
                    <strong>{detail?.title || detailError || 'Loading notification…'}</strong>
                    <button type="button" className="underline" onClick={() => setParams((current) => {
                      const next = new URLSearchParams(current);
                      next.delete('notification');
                      return next;
                    }, { replace: true })}>Back to list</button>
                  </div>
                  {detail && (
                    <>
                      <p className="mt-1 text-[11px]">{String(detail.channels.source_app || 'Igris')}</p>
                      <p className="mt-2 whitespace-pre-wrap break-words">{detail.body}</p>
                    </>
                  )}
                </div>
              )}
          <form
            onSubmit={handleAdd}
            className="p-3 flex flex-col gap-2 shrink-0"
            style={{ borderBottom: '1px solid var(--color-border)' }}
          >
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
                <input type="checkbox" checked={daily} onChange={(e) => {
                  setDaily(e.target.checked);
                  setNewRemindAt('');
                }} />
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

          <div className="overflow-y-auto flex-1 divide-y" style={{ borderColor: 'var(--color-border)' }}>
            <div className="px-4 py-2.5">
              <div className="flex items-center justify-between mb-1.5">
                <span className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: 'var(--color-text-secondary)' }}>
                  Remaining Tasks ({tasks.length})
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
              {tasks.length === 0 ? (
                <p className="text-xs py-2" style={{ color: 'var(--color-text-secondary)' }}>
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
                        <div className="text-xs font-medium break-words" style={{ color: 'var(--color-text)' }}>
                          {task.title}
                        </div>
                        {task.remind_at_ist && (
                          <div className="flex items-center gap-1 text-[11px] mt-0.5" style={{ color: 'var(--color-text-secondary)' }}>
                            <Clock size={10} />
                            <span>{task.remind_at_ist}</span>
                          </div>
                        )}
                      </div>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleDone(task.id)}
                        className="shrink-0 inline-flex items-center gap-1 text-[11px] px-2 py-1 rounded cursor-pointer"
                        style={{
                          background: 'color-mix(in srgb, var(--color-accent) 14%, transparent)',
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
                <div className="mt-3 pt-2" style={{ borderTop: '1px dashed var(--color-border)' }}>
                  <div className="text-[11px] mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                    Deleted (retained; per-task approval required to purge)
                  </div>
                  <div className="space-y-1">
                    {deletedTasks.map((task) => (
                      <div
                        key={task.id}
                        className="flex items-center justify-between gap-2 px-2 py-1.5 rounded text-xs"
                        style={{ background: 'var(--color-bg-primary)', opacity: 0.78 }}
                      >
                        <span className="truncate line-through" style={{ color: 'var(--color-text-secondary)' }}>
                          {task.title}
                        </span>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleRequestPurge(task)}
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
            </div>

            {jobs.length > 0 && (
              <div className="px-4 py-2.5" style={{ borderBottom: '1px solid var(--color-border)' }}>
                <div className="text-[11px] font-semibold uppercase tracking-wide mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                  Background Jobs
                </div>
                <div className="space-y-1.5">
                  {jobs.slice(0, 5).map((job) => (
                    <div
                      key={job.id}
                      className="p-2 rounded-lg text-xs"
                      style={{ background: 'var(--color-bg-primary)' }}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold truncate" style={{ color: 'var(--color-text)' }}>
                          {job.title}
                        </span>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <span className="text-[10px] uppercase" style={{ color: 'var(--color-text-secondary)' }}>
                            {job.status}
                          </span>
                          {(job.status === 'queued' || job.status === 'running') && (
                            <button
                              type="button"
                              onClick={() => {
                                void apiFetch(`/v1/tasks/jobs/${job.id}/cancel`, {
                                  method: 'POST',
                                  headers: { 'X-Igris-Client': 'web' },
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
                      <p className="text-[11px] whitespace-pre-wrap mt-0.5" style={{ color: 'var(--color-text-secondary)' }}>
                        {job.message}
                      </p>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div className="px-4 py-2.5">
              <div className="text-[11px] font-semibold uppercase tracking-wide mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
                Notifications
              </div>
              {feed.length === 0 ? (
                <p className="text-xs py-1" style={{ color: 'var(--color-text-secondary)' }}>
                  No notifications yet.
                </p>
              ) : (
                <div className="space-y-2">
                  {feed.map((n) => (
                    <div
                      key={n.id}
                      className="p-2 rounded-lg text-xs"
                      style={{ background: 'var(--color-bg-primary)' }}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <button type="button" onClick={() => openNotification(n.id)} className="cursor-pointer text-left font-semibold hover:underline" style={{ color: 'var(--color-text)' }}>
                          {n.title}
                        </button>
                        {n.followup_at && !n.acknowledged && (
                          <span className="text-[10px]">Follow-up sent</span>
                        )}
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => void speakNotification(n, true)}
                            className="p-1 rounded cursor-pointer"
                            title="Speak aloud"
                            style={{ color: 'var(--color-text-secondary)' }}
                          >
                            <Volume2 size={12} />
                          </button>
                          {!n.acknowledged && (
                            <button
                              type="button"
                              onClick={() => handleAck(n.id)}
                              className="text-[10px] underline cursor-pointer"
                              style={{ color: 'var(--color-accent)' }}
                            >
                              Mark seen
                            </button>
                          )}
                        </div>
                      </div>
                      <p className="text-[11px] whitespace-pre-wrap mt-1" style={{ color: 'var(--color-text-secondary)' }}>
                        {n.body}
                      </p>
                      <div className="mt-1 flex items-center gap-2 text-[10px]" style={{ color: 'var(--color-text-secondary)' }}>
                        <span>{String(n.channels.source_app || 'Igris')}</span>
                        {n.channels.important ? <span>Important</span> : !n.acknowledged && (
                          <button type="button" onClick={() => void markImportant(n.id)} className="underline cursor-pointer">Mark important</button>
                        )}
                      </div>
                    </div>
                  ))}
                  {cursor && (
                    <button type="button" onClick={() => void loadOlder()} disabled={loadingOlder} className="text-xs underline cursor-pointer">
                      {loadingOlder ? 'Loading…' : 'Load older notifications'}
                    </button>
                  )}
                </div>
              )}
            </div>
          </div>

          {channels && (
            <div
              className="px-4 py-2 text-[10px] flex flex-wrap gap-2 shrink-0"
              style={{
                borderTop: '1px solid var(--color-border)',
                color: 'var(--color-text-secondary)',
              }}
            >
              <span>In-App: {channels.in_app.enabled ? 'on' : 'off'}</span>
              <span>Voice: {channels.voice.backend}</span>
              <span>Desktop alerts: {channels.windows_toast.enabled ? 'on' : 'off'}</span>
              <span>Email: {channels.email.enabled ? 'configured' : 'not configured'}</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
