import { ChatArea } from '../components/Chat/ChatArea';
import { SystemPanel } from '../components/Chat/SystemPanel';
import { useAppStore } from '../lib/store';

export function ChatPage() {
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);

  return (
    <div className="flex h-full min-w-0 flex-col overflow-hidden min-[680px]:flex-row">
      <div className="min-h-0 flex-1 min-w-0">
        <ChatArea />
      </div>
      {systemPanelOpen && (
        <aside aria-label="System panel" className="h-[min(42dvh,21rem)] w-full min-h-0 shrink-0 border-t border-[var(--color-border)] min-[680px]:h-full min-[680px]:w-[clamp(11rem,27vw,17.5rem)] min-[680px]:border-t-0">
          <SystemPanel />
        </aside>
      )}
    </div>
  );
}
