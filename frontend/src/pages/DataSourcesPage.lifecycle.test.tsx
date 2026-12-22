import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));

import { preferredGmailConnector, SyncStatusDisplay } from './DataSourcesPage';
import type { SyncStatus } from '../types/connectors';

const baseStatus: SyncStatus = {
  state: 'idle',
  items_synced: 0,
  items_total: 0,
  last_sync: null,
  error: null,
};

function renderStatus(sync: SyncStatus, disabled = false): string {
  return renderToStaticMarkup(
    <SyncStatusDisplay
      chunks={0}
      sync={sync}
      unitLabel="items"
      connectorId="obsidian"
      disabled={disabled}
      onSyncTriggered={vi.fn()}
    />,
  );
}

describe('connector lifecycle status', () => {
  it('prefers the working Gmail transport when both report the same indexed corpus', () => {
    const failed = { ...baseStatus, state: 'error' as const, error: 'Permission denied' };
    const working = { ...baseStatus, last_sync: '2026-12-16T12:00:00Z' };
    expect(preferredGmailConnector(5, 5, failed, working)).toBe('gmail_imap');
    expect(preferredGmailConnector(5, 5, working, failed)).toBe('gmail');
  });

  it('renders pending cleanup without a competing sync action', () => {
    const html = renderStatus({ ...baseStatus, state: 'stopping' });

    expect(html).toContain('Disconnect pending');
    expect(html).toContain('cleaned up before this source disconnects');
    expect(html).not.toContain('<button');
  });

  it('disables sync while another connector lifecycle action is active', () => {
    const html = renderStatus(baseStatus, true);

    expect(html).toContain('Sync Now');
    expect(html).toMatch(/<button[^>]*disabled/);
  });
});
