import { EnergyDashboard } from '../components/Dashboard/EnergyDashboard';
import { TraceDebugger } from '../components/Dashboard/TraceDebugger';
import { useAppStore } from '../lib/store';

export function DashboardPage() {
  const now = new Date();
  const model = useAppStore((s) => s.selectedModel);
  const conversations = useAppStore((s) => s.conversations.length);
  const queued = useAppStore((s) => s.queuedMessages.length);
  const stamp = now.toLocaleString();

  return (
    <div className="flex-1 overflow-y-auto px-4 sm:px-6 py-6 sm:py-10">
      <div className="max-w-5xl mx-auto min-w-0">
        <header className="mb-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h1 className="text-lg font-semibold" style={{ color: 'var(--color-text)' }}>
              System Overview
            </h1>
            <div className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
              {stamp}
            </div>
          </div>
          <p className="text-sm mt-2 max-w-2xl" style={{ color: 'var(--color-text-secondary)' }}>
            Model activity, chat history, and pending work on this device.
          </p>
        </header>

        <dl className="mb-4 grid grid-cols-[repeat(auto-fit,minmax(min(100%,10rem),1fr))] gap-3">
          {[
            ['Selected model', model || 'Automatic'],
            ['Conversations', conversations.toLocaleString()],
            ['Queued messages', queued.toLocaleString()],
          ].map(([label, value]) => (
            <div key={label} className="min-w-0 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-4">
              <dt className="text-xs text-[var(--color-text-secondary)]">{label}</dt>
              <dd className="mt-1 break-words text-sm font-semibold">{value}</dd>
            </div>
          ))}
        </dl>

        <div className="mb-4">
          <EnergyDashboard />
        </div>

        <TraceDebugger />
      </div>
    </div>
  );
}
