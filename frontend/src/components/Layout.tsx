import { useEffect, useRef, useState } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router';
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

  return (
    <div className="flex flex-col h-full w-full overflow-hidden relative" style={{ paddingTop: '3px' }}>
      <div className="hud-backdrop" aria-hidden="true" />
      <SystemPulse apiReachable={apiReachable} />
      <PersonalNotifications />
      <ApprovalBell />

      {/* Health check banner */}
      {apiReachable === false && (
        <div
          className="flex items-center gap-3 px-4 py-2 text-sm shrink-0"
          style={{
            background: 'color-mix(in srgb, var(--color-error) 8%, transparent)',
            borderBottom: '1px solid color-mix(in srgb, var(--color-error) 15%, transparent)',
            color: 'var(--color-text)',
          }}
        >
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0"
            style={{ background: 'var(--color-error)' }}
          />
          <span>Cannot reach OpenJarvis backend</span>
          <button
            onClick={() => navigate('/settings')}
            className="text-sm underline cursor-pointer ml-auto shrink-0"
            style={{ color: 'var(--color-accent)' }}
          >
            Change URL
          </button>
        </div>
      )}

      <div className="flex flex-1 min-h-0 relative z-10">
        <Sidebar />
        {sidebarOpen && (
          <div
            className="fixed inset-0 z-20 bg-black/40 md:hidden"
            onClick={() => useAppStore.getState().setSidebarOpen(false)}
          />
        )}
        <main className="flex-1 flex flex-col min-w-0 h-full relative overflow-hidden" style={{ background: 'transparent' }}>
          <div className="flex-1 flex flex-col min-w-0 min-h-0 relative z-[2]">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
