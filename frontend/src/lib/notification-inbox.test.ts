import { describe, expect, it } from 'vitest';
import type { PersonalNotification } from './api';
import {
  extractValidatedSourceUrl,
  formatBriefingSlotHint,
  getBriefingTonePreviewSample,
  normalizeBriefingTimes,
  partitionNotifications,
  validateSourceUrl,
} from './notification-inbox';

function makeNotif(overrides: Partial<PersonalNotification> = {}): PersonalNotification {
  return {
    id: overrides.id ?? 'a1b2c3d4e5f6',
    kind: overrides.kind ?? 'activity',
    title: overrides.title ?? 'Alert',
    body: overrides.body ?? 'Detail body',
    speak_text: overrides.speak_text ?? 'Alert.',
    task_id: overrides.task_id ?? null,
    channels: overrides.channels ?? { source_app: 'Igris' },
    created_at: overrides.created_at ?? '2026-12-31T10:00:00+00:00',
    created_at_ist: overrides.created_at_ist ?? '2026-12-31 03:30 PM IST',
    acknowledged: overrides.acknowledged ?? false,
  };
}

describe('notification-inbox helpers', () => {
  it('validates authentic watched YouTube/Telegram links and rejects ports, redirects, and auth paths', () => {
    expect(validateSourceUrl('https://www.youtube.com/watch?v=abc123DEF45')).toBe(
      'https://www.youtube.com/watch?v=abc123DEF45',
    );
    expect(validateSourceUrl('https://youtu.be/abc123DEF45')).toBe(
      'https://youtu.be/abc123DEF45',
    );
    expect(validateSourceUrl('https://www.youtube.com/shorts/abc123DEF45')).toBe(
      'https://www.youtube.com/shorts/abc123DEF45',
    );
    expect(validateSourceUrl('https://www.youtube.com/channel/UC' + 'x'.repeat(22))).toBe(
      'https://www.youtube.com/channel/UC' + 'x'.repeat(22),
    );
    expect(validateSourceUrl('https://www.youtube.com/@igris_demo')).toBe(
      'https://www.youtube.com/@igris_demo',
    );
    expect(validateSourceUrl('https://t.me/channel_name/42')).toBe(
      'https://t.me/channel_name/42',
    );
    expect(validateSourceUrl('https://t.me/s/channel_name/42')).toBe(
      'https://t.me/s/channel_name/42',
    );

    // Reject HTTP, custom ports (including explicit :443), credentials, redirects, auth, and non-watched hosts.
    for (const bad of [
      'http://www.youtube.com/watch?v=abc123DEF45',
      'https://www.youtube.com:8443/watch?v=abc123DEF45',
      'https://youtu.be:443/abc123DEF45',
      'https://t.me:9000/channel_name/42',
      'https://www.youtube.com/redirect?q=https://evil.example.com',
      'https://www.youtube.com/attribution_link?u=/watch?v=abc123DEF45',
      'https://www.youtube.com/watch?v=abc123DEF45&continue=https://evil.example.com',
      'https://www.youtube.com/signin',
      'https://t.me/share/url?url=https://evil.example.com',
      'https://t.me/login',
      'https://t.me/joinchat/secret',
      'https://www.instagram.com/some_user',
      'https://mail.google.com/mail/u/0/#inbox',
      'javascript:alert(1)',
      'https://evil.example.com/phish',
      'https://user:pass@youtu.be/abc123DEF45',
      'https://youtu.be/abc123DEF45\nnewline',
    ]) {
      expect(validateSourceUrl(bad), bad).toBeNull();
    }

    expect(
      extractValidatedSourceUrl(
        makeNotif({
          body: 'Launch clip\nhttps://www.youtube.com/watch?v=xyz123ABC45.',
          channels: { source_app: 'YouTube' },
        }),
      ),
    ).toBe('https://www.youtube.com/watch?v=xyz123ABC45');
    // Non-YouTube/Telegram source_app always falls back to Igris detail.
    expect(
      extractValidatedSourceUrl(
        makeNotif({
          body: 'https://www.youtube.com/watch?v=xyz123ABC45',
          channels: { source_app: 'WhatsApp' },
        }),
      ),
    ).toBeNull();
  });

  it('partitions unread strictly above seen, deduplicates, and hides dismissed seen rows only', () => {
    const olderUnread = makeNotif({
      id: 'u1',
      created_at: '2026-12-31T08:00:00+00:00',
      acknowledged: false,
    });
    const newerSeen = makeNotif({
      id: 's1',
      created_at: '2026-12-31T12:00:00+00:00',
      acknowledged: true,
    });
    const dismissedSeen = makeNotif({
      id: 's2',
      created_at: '2026-12-31T11:00:00+00:00',
      acknowledged: true,
    });
    const newerUnread = makeNotif({
      id: 'u2',
      created_at: '2026-12-31T09:00:00+00:00',
      acknowledged: false,
    });

    const { unread, seen } = partitionNotifications(
      [olderUnread, newerSeen, dismissedSeen, newerUnread, olderUnread],
      new Set(['s2', 'u1']),
    );
    expect(unread.map((n) => n.id)).toEqual(['u2', 'u1']);
    expect(seen.map((n) => n.id)).toEqual(['s1']);
  });

  it('normalizes briefing schedule times and provides tone preview samples', () => {
    expect(normalizeBriefingTimes(['21:00', '08:30', 'bad', '08:30', '13:00'])).toEqual([
      '08:30',
      '13:00',
      '21:00',
    ]);
    expect(formatBriefingSlotHint('13:00')).toContain('1:00 PM IST');
    expect(getBriefingTonePreviewSample('brief')).toContain('2 unread emails');
    expect(getBriefingTonePreviewSample('conversational')).toContain("Here's what's new");
    expect(getBriefingTonePreviewSample('formal')).toContain('Here are your recent updates');
  });
});
