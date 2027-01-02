import { useEffect, useRef, useState } from 'react';
import { AppWindow, Globe, MonitorSmartphone, Smartphone, X } from 'lucide-react';
import { apiFetch, isTauri } from '../lib/api';
import { useAppStore } from '../lib/store';

interface Session {
  kind: string;
  platform: string;
  started: number;
  age: number;
  current: boolean;
  busy: boolean;
  visible: boolean;
}

function platform() {
  const agent = navigator.userAgent;
  if (/Android/.test(agent)) return 'Android';
  if (/iPhone|iPad/.test(agent)) return 'iOS';
  if (/Windows/.test(agent)) return 'Windows';
  if (/Mac/.test(agent)) return 'macOS';
  if (/Linux/.test(agent)) return 'Linux';
  return 'Other';
}

export function refreshSharedViews() {
  void useAppStore.getState().syncConversations();
  window.dispatchEvent(new Event('igris-activity'));
  window.dispatchEvent(new Event('igris-shared-change'));
}

export function OpenSessions({ refreshCount }: { refreshCount: number }) {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [offline, setOffline] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const version = useRef<string | null>(null);
  const [id] = useState(() => crypto.randomUUID());
  const busy = useAppStore(s => s.streamState.isStreaming);

  useEffect(() => {
    let stopped = false;
    let timer: number;
    let controller: AbortController | undefined;
    async function pulse(leaving = false) {
      clearTimeout(timer);
      controller?.abort();
      const current = controller = new AbortController();
      const timeout = window.setTimeout(() => current.abort(), 8000);
      try {
        const result = await apiFetch('/v1/open-sessions', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Igris-Client': isTauri() ? 'desktop' : 'web' },
          signal: current.signal, keepalive: leaving,
          body: JSON.stringify({ window: id, platform: platform(), visible: !document.hidden, busy, leaving }),
        });
        if (leaving) return;
        if (!result.ok) throw new Error();
        const data = await result.json();
        if (stopped || current !== controller) return;
        if (!Array.isArray(data.sessions)) throw new Error();
        setSessions(data.sessions);
        setOffline(false);
        if (!document.hidden) {
          if (version.current !== null && version.current !== data.version) refreshSharedViews();
          version.current = data.version;
        }
      } catch {
        if (!stopped && !leaving && current === controller) {
          setSessions([]);
          setOffline(true);
        }
      } finally {
        clearTimeout(timeout);
        if (!stopped && !leaving && current === controller) {
          timer = window.setTimeout(pulse, document.hidden ? 25000 : 3000);
        }
      }
    }
    const resume = () => void pulse();
    const leave = () => void pulse(true);
    void pulse();
    window.addEventListener('pageshow', resume);
    window.addEventListener('pagehide', leave);
    window.addEventListener('online', resume);
    document.addEventListener('visibilitychange', resume);
    return () => {
      stopped = true;
      clearTimeout(timer);
      controller?.abort();
      window.removeEventListener('pageshow', resume);
      window.removeEventListener('pagehide', leave);
      window.removeEventListener('online', resume);
      document.removeEventListener('visibilitychange', resume);
    };
  }, [id, busy, refreshCount]);

  return <>
    <button type="button" className="sessions-toggle" aria-label="Open sessions" aria-haspopup="dialog"
      title="Open sessions" onClick={() => dialog.current?.showModal()}>
      <MonitorSmartphone size={17} />
      {!!sessions.length && <span>{sessions.length}</span>}
    </button>
    <dialog ref={dialog} className="sessions-dialog" aria-labelledby="sessions-title"
      onClick={e => { if (e.target === dialog.current) dialog.current.close(); }}>
      <div>
        <div className="flex items-center justify-between">
          <h2 id="sessions-title">Open sessions</h2>
          <button type="button" className="p-2 cursor-pointer" aria-label="Close sessions" onClick={() => dialog.current?.close()}><X size={17}/></button>
        </div>
        <p role="status">{offline ? 'Session list unavailable. Check the local backend and its version.'
          : sessions.length ? 'Windows and devices connected to this Igris backend.' : 'Checking for sessions…'}</p>
        <ul>{sessions.map((s, i) => {
          const mobile = s.kind.startsWith('companion');
          const Icon = mobile ? Smartphone : s.kind === 'desktop' ? AppWindow : Globe;
          const name = mobile ? 'Companion' : s.kind === 'desktop' ? 'Desktop app' : 'Browser';
          return <li key={i}>
            <Icon size={19} aria-hidden="true" />
            <div><strong>{name} · {s.platform}</strong>{s.current && <em>This window</em>}
              <p>{s.busy ? 'Working' : s.visible ? 'Active' : 'Background'} · Opened {new Date(s.started * 1000).toLocaleTimeString()} · {s.age < 5 ? 'Just seen' : s.age + 's ago'}</p>
            </div>
          </li>;
        })}</ul>
      </div>
    </dialog>
  </>;
}
