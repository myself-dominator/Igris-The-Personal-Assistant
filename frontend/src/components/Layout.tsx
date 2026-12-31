import { Suspense, useEffect, useRef, useState } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router';
import { PanelLeft, PanelRightClose, PanelRightOpen } from 'lucide-react';
import { ApprovalBell } from './ApprovalBell';
import { PersonalNotifications } from './PersonalNotifications';
import { Sidebar } from './Sidebar/Sidebar';
import { SystemPulse } from './SystemPulse';
import { useAppStore } from '../lib/store';
import { apiFetch, checkHealth, getBase, isTauri } from '../lib/api';
import { toast } from 'sonner';
import { DEFAULT_VOICE_SHORTCUT, normalizeVoiceShortcut, useVoiceShortcutRequest, voiceShortcutForEvent } from '../lib/voice-shortcut';

export function Layout() {
  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const toggleSidebar = useAppStore((s) => s.toggleSidebar);
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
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
  }, []);

  const navigate = useNavigate();
  const { pathname } = useLocation();
  const chatNavigation = useRef({ pathname, navigate });
  chatNavigation.current = { pathname, navigate };
  const voiceShortcut = useAppStore((s) => s.settings.voiceShortcut ?? DEFAULT_VOICE_SHORTCUT);
  const speechEnabled = useAppStore((s) => s.settings.speechEnabled);

  useEffect(() => {
    const shortcut = normalizeVoiceShortcut(voiceShortcut);
    if (!shortcut || !speechEnabled) return;
    let cancelled = false;
    const request = () => {
      if (cancelled) return;
      if (document.hasFocus() && document.activeElement?.hasAttribute('data-voice-shortcut-capture')) return;
      useVoiceShortcutRequest.setState({ pending: true });
      if (chatNavigation.current.pathname !== '/') void chatNavigation.current.navigate('/');
    };
    if (isTauri()) {
      const registration = import('@tauri-apps/plugin-global-shortcut').then(async ({ register, unregister }) => {
        if (cancelled) return;
        let pressed = false;
        await register(shortcut, (event) => {
          if (event.state === 'Released') { pressed = false; return; }
          if (pressed || cancelled) return;
          pressed = true;
          request();
        });
        return () => unregister(shortcut);
      }).catch(() => {
        if (!cancelled) toast.error(`Could not register ${shortcut}. Choose another voice shortcut in Settings.`);
      });
      return () => {
        cancelled = true;
        void registration.then((unregister) => unregister?.()).catch(() => {});
      };
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.repeat || event.isComposing || event.defaultPrevented || voiceShortcutForEvent(event) !== shortcut) return;
      event.preventDefault();
      request();
    };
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
    <div className="flex flex-col h-full w-full overflow-hidden relative" style={{ paddingTop: '3px' }}>
      <div className="hud-backdrop" aria-hidden="true" />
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
            className="fixed inset-0 z-20 bg-black/50 lg:hidden"
            onClick={() => useAppStore.getState().setSidebarOpen(false)}
            aria-hidden="true"
          />
        )}
        <main className="flex-1 flex flex-col min-w-0 h-full relative overflow-hidden" style={{ background: 'transparent' }}>
          <header
            className="relative z-30 flex items-center justify-between gap-2 px-2 sm:px-3 h-11 shrink-0"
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
              <span
                className="text-xs font-semibold tracking-wide truncate lg:hidden"
                style={{ color: 'var(--color-text)' }}
              >
                Igris
              </span>
            </div>
            <div className="flex items-center gap-1 shrink-0">
              <PersonalNotifications />
              <ApprovalBell />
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
              <Outlet />
            </Suspense>
          </div>
        </main>
      </div>
    </div>
  );
}
