import { ChatArea } from '../components/Chat/ChatArea';
import { SystemPanel } from '../components/Chat/SystemPanel';
import { useAppStore } from '../lib/store';

export function ChatPage() {
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);
  const setSystemPanelOpen = useAppStore((s) => s.setSystemPanelOpen);

  return (
    <div className="flex h-full min-w-0 overflow-hidden relative">
      <div className="flex-1 min-w-0">
        <ChatArea />
      </div>
      {systemPanelOpen && (
        <>
          <div
            className="absolute inset-0 z-20 bg-black/50 lg:hidden"
            onClick={() => setSystemPanelOpen(false)}
            aria-hidden="true"
          />
          <div className="absolute top-0 right-0 bottom-0 z-30 lg:relative lg:z-auto lg:h-full shrink-0 max-w-[90vw]">
            <SystemPanel />
          </div>
        </>
      )}
    </div>
  );
}
