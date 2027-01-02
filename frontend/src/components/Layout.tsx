import { Suspense, useEffect, useRef, useState } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router';
import { PanelLeft, PanelRightClose, PanelRightOpen, RefreshCw } from 'lucide-react';
import { PersonalNotifications } from './PersonalNotifications';
import { OpenSessions } from './OpenSessions';
import { Sidebar } from './Sidebar/Sidebar';
import { SystemPulse } from './SystemPulse';
import { useAppStore } from '../lib/store';
import { apiFetch, checkHealth, getBase, isTauri } from '../lib/api';
import { toast } from 'sonner';
import { configureNativeVoiceShortcut, DEFAULT_VOICE_SHORTCUT, normalizeVoiceShortcut, useVoiceShortcutRequest, voiceShortcutForEvent } from '../lib/voice-shortcut';

export function Layout({ onRefresh, refreshCount }: { onRefresh: () => void; refreshCount: number }) {
  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const toggleSidebar = useAppStore((s) => s.toggleSidebar);
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
  useEffect(() => {
    // A docked panel must never turn into an open drawer over the composer.
    const drawer = window.matchMedia('(max-width: 679px)');
    const compact = window.matchMedia('(max-width: 1199px)');
    const collapse = () => {
      const state = useAppStore.getState();
      if (drawer.matches && state.sidebarOpen) state.setSidebarOpen(false);
      if (compact.matches && state.systemPanelOpen) state.setSystemPanelOpen(false);
    };
    collapse();
    drawer.addEventListener('change', collapse);
    compact.addEventListener('change', collapse);
    return () => {
      drawer.removeEventListener('change', collapse);
      compact.removeEventListener('change', collapse);
    };
  }, []);

  const [apiReachable, setApiReachable] = useState<boolean | null>(null);

  useEffect(() => {
    const check = () => checkHealth().then(setApiReachable);
    check();
    const interval = setInterval(check, 30000);
    const onFocus = () => check();
    window.addEventListener('focus', onFocus);
    return () => {
      clearInterval(interval);
      window.removeEventListener('focus', onFocus);
    };
  }, [refreshCount]);

  useEffect(() => {
    if (!isTauri()) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey ||
          (event.target instanceof HTMLElement && event.target.hasAttribute('data-voice-shortcut-capture'))) return;
      const refreshKey = event.key === 'F5' && !event.ctrlKey && !event.metaKey;
      const refreshCombo = event.key.toLowerCase() === 'r' && (event.ctrlKey || event.metaKey);
      if (!refreshKey && !refreshCombo) return;
      event.preventDefault();
      if (!event.repeat) onRefresh();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onRefresh]);

  const navigate = useNavigate();
  const { pathname } = useLocation();
  const chatNavigation = useRef({ pathname, navigate });
  chatNavigation.current = { pathname, navigate };
  const voiceShortcut = useAppStore((s) => s.settings.voiceShortcut ?? DEFAULT_VOICE_SHORTCUT);
  const speechEnabled = useAppStore((s) => s.settings.speechEnabled);

  useEffect(() => {
    const shortcut = normalizeVoiceShortcut(voiceShortcut);
    let cancelled = false;
    let registered = false;
    const capturingShortcut = () => document.hasFocus() &&
      document.activeElement?.hasAttribute('data-voice-shortcut-capture');
    const request = () => {
      if (cancelled || capturingShortcut()) return;
      useVoiceShortcutRequest.setState({ pending: true });
      if (chatNavigation.current.pathname !== '/') void chatNavigation.current.navigate('/');
    };
    const onKey = (event: KeyboardEvent) => {
      if (!shortcut || registered || event.repeat || event.isComposing || event.defaultPrevented ||
          capturingShortcut() || voiceShortcutForEvent(event) !== shortcut) return;
      event.preventDefault();
      request();
    };
    if (isTauri()) {
      window.addEventListener('keydown', onKey);
      const listener = import('@tauri-apps/api/event').then(({ listen }) => listen('igris-voice-shortcut', request));
      void listener.then(async () => {
        if (!cancelled) {
          await configureNativeVoiceShortcut(shortcut ?? '');
          registered = !!shortcut;
        }
      }).catch(() => {
        if (!cancelled && shortcut) toast.error(`${shortcut} is available only while Igris has focus. Choose a different voice shortcut in Settings to use it in the background.`);
      });
      return () => {
        cancelled = true;
        window.removeEventListener('keydown', onKey);
        void listener.then((unlisten) => unlisten()).catch(() => {});
      };
    }
    if (!shortcut || !speechEnabled) return;
    window.addEventListener('keydown', onKey);
    const controller = new AbortController();
    let retry: number | undefined;
    const listenForWindowsShortcut = async () => {
      try {
        const apiHost = new URL(getBase() || window.location.href).hostname;
        if (!['127.0.0.1', 'localhost', '[::1]'].includes(apiHost)) return;
        const response = await apiFetch(`/v1/tasks/voice/shortcut/events?shortcut=${encodeURIComponent(shortcut)}`, {
          signal: controller.signal,
        });
        if (response.ok && response.body) {
          const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
          let buffer = '';
          try {
            for (;;) {
              const { value, done } = await reader.read();
              if (done) break;
              buffer += value;
              const events = buffer.split('\n\n');
              buffer = events.pop() ?? '';
              for (const event of events) {
                const pressedAt = /^data: (\d+)$/.exec(event);
                if (pressedAt && Math.abs(Date.now() - Number(pressedAt[1])) < 5000) request();
              }
            }
          } finally {
            reader.releaseLock();
          }
        }
      } catch {
        // The focused-tab shortcut still works while the native bridge reconnects.
      }
      if (!cancelled) retry = window.setTimeout(() => void listenForWindowsShortcut(), 5000);
    };
    void listenForWindowsShortcut();
    return () => {
      cancelled = true;
      controller.abort();
      window.clearTimeout(retry);
      window.removeEventListener('keydown', onKey);
    };
  }, [speechEnabled, voiceShortcut]);

  const PanelIcon = systemPanelOpen ? PanelRightClose : PanelRightOpen;

  return (
    <div className="flex flex-col h-full w-full overflow-hidden relative">

      <SystemPulse apiReachable={apiReachable} />

      {/* Health check banner */}
      {apiReachable === false && (
        <div
          className="relative z-40 flex flex-wrap items-center gap-x-3 gap-y-1 px-3 sm:px-4 py-2 text-xs sm:text-sm shrink-0"
          style={{
            background: 'color-mix(in srgb, var(--color-error) 10%, var(--color-bg-secondary))',
            borderBottom: '1px solid color-mix(in srgb, var(--color-error) 20%, transparent)',
            color: 'var(--color-text)',
          }}
        >
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0"
            style={{ background: 'var(--color-error)' }}
          />
          <span className="min-w-0">Cannot reach Igris backend</span>
          <button
            onClick={() => navigate('/settings')}
            className="text-xs sm:text-sm underline cursor-pointer ml-auto shrink-0"
            style={{ color: 'var(--color-accent)' }}
          >
            Change URL
          </button>
        </div>
      )}

      <div className="flex flex-1 min-h-0 relative z-10 overflow-hidden">
        <Sidebar />
        {sidebarOpen && (
          <div
            className="absolute inset-0 z-40 bg-black/50 min-[680px]:hidden"
            onClick={() => useAppStore.getState().setSidebarOpen(false)}
            aria-hidden="true"
          />
        )}
        <main className="isolate flex-1 flex flex-col min-w-0 h-full relative overflow-hidden" style={{ background: 'transparent' }}>
          <header
            className="relative z-30 flex items-center justify-between gap-2 px-3 sm:px-5 h-14 shrink-0"
            style={{
              background: 'color-mix(in srgb, var(--color-bg) 88%, transparent)',
              backdropFilter: 'blur(12px)',
              WebkitBackdropFilter: 'blur(12px)',
              borderBottom: '1px solid var(--color-border-subtle)',
            }}
          >
            <div className="flex items-center gap-2 min-w-0">
              {!sidebarOpen && (
                <button
                  type="button"
                  onClick={toggleSidebar}
                  aria-label="Open sidebar"
                  title="Open sidebar"
                  className="p-2 rounded-lg transition-colors cursor-pointer shrink-0"
                  style={{ color: 'var(--color-text-secondary)' }}
                >
                  <PanelLeft size={18} />
                </button>
              )}
              {!sidebarOpen && <img src="/igris-mark.svg" alt="Igris" className="h-7 w-7 shrink-0" />}
              <span className="igris-connection" role="status">
                <i data-state={apiReachable === null ? 'checking' : apiReachable ? 'online' : 'offline'} />
                {apiReachable === null ? 'Connecting' : apiReachable ? 'Connected' : 'Offline'}
              </span>
            </div>
            <div className="flex items-center gap-1 shrink-0">
              <OpenSessions refreshCount={refreshCount} />
              <button type="button" onClick={onRefresh} aria-label="Refresh view" title={isTauri() ? 'Refresh view (F5)' : 'Refresh view'}
                className="p-2 rounded-lg cursor-pointer" style={{ color: 'var(--color-text-secondary)' }}>
                <RefreshCw key={refreshCount} className={refreshCount ? 'refresh-turn' : ''} size={16} aria-hidden="true" />
              </button>
              <PersonalNotifications />
              {pathname === '/' && (
                <button
                  type="button"
                  onClick={toggleSystemPanel}
                  className="p-2 rounded-lg transition-colors cursor-pointer shrink-0"
                  style={{
                    color: systemPanelOpen ? 'var(--color-accent)' : 'var(--color-text-secondary)',
                    background: systemPanelOpen ? 'var(--color-accent-subtle)' : 'transparent',
                  }}
                  aria-label={`${systemPanelOpen ? 'Hide' : 'Show'} system panel`}
                  title={`${systemPanelOpen ? 'Hide' : 'Show'} system panel (${navigator.platform.includes('Mac') ? '⌘' : 'Ctrl'}+I)`}
                >
                  <PanelIcon size={17} />
                </button>
              )}
            </div>
          </header>
          <div className="flex-1 flex flex-col min-w-0 min-h-0 relative z-[2]">
            <Suspense fallback={<div role="status" className="p-4 text-sm">Loading page…</div>}>
              <Outlet key={pathname === '/' ? 'chat' : refreshCount} />
            </Suspense>
          </div>
        </main>
      </div>
    </div>
  );
}
