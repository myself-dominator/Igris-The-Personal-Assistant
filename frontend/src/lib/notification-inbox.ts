import type { PersonalNotification } from './api';
import { isTauri } from './api';

export interface BriefingSchedule {
  enabled: boolean;
  times: string[];
  timezone: 'IST';
  next_briefing_ist?: string;
}

const YOUTUBE_HOSTS = new Set(['www.youtube.com', 'youtube.com', 'm.youtube.com']);
const TELEGRAM_HOSTS = new Set(['t.me', 'telegram.me']);
const VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const CHANNEL_ID_RE = /^UC[A-Za-z0-9_-]{22}$/;
const HANDLE_RE = /^@[A-Za-z0-9._-]{3,30}$/;
const TG_USERNAME_RE = /^[A-Za-z][A-Za-z0-9_]{3,31}$/;
const TG_RESERVED_PATHS = new Set([
  'login',
  'auth',
  'logout',
  'joinchat',
  'addlist',
  'addstickers',
  'addemoji',
  'addtheme',
  'share',
  'proxy',
  'socks',
  'iv',
  'confirmphone',
  'setlanguage',
  'contact',
  'c',
]);
const BLOCKED_PATH_SEGMENTS = new Set([
  'redirect',
  'auth',
  'oauth',
  'oauth2',
  'login',
  'signin',
  'signup',
  'logout',
  'accounts',
  'account',
  'consent',
  'attribution_link',
  'verify',
  'share',
]);
const BLOCKED_QUERY_KEYS = new Set([
  'redirect',
  'redirect_uri',
  'redirect_url',
  'url',
  'u',
  'next',
  'continue',
  'return',
  'return_to',
  'goto',
  'dest',
  'destination',
  'target',
  'q',
  'token',
  'code',
  'auth',
]);

const DISMISSED_STORAGE_KEY = 'igris-dismissed-notifications';
const MAX_DISMISSED_IDS = 500;
const CLOCK_RE = /^(?:[01]\d|2[0-3]):[0-5]\d$/;

const TONE_PREVIEWS: Record<string, string> = {
  brief: '1 PM briefing: 2 unread emails, 1 event at 3 PM, 2 tasks due.',
  conversational:
    "Here's what's new for your 1 PM briefing: two unread emails, one calendar event at 3 PM, and two tasks still open.",
  formal:
    'Here are your recent updates for 1:00 PM IST. You have two unread inbox emails, one scheduled event at 3:00 PM IST, and two active tasks.',
};

function hasBlockedPathOrQuery(parsed: URL): boolean {
  const segments = parsed.pathname
    .split('/')
    .map((part) => part.trim().toLowerCase())
    .filter(Boolean);
  if (segments.some((part) => BLOCKED_PATH_SEGMENTS.has(part))) return true;
  for (const key of parsed.searchParams.keys()) {
    if (BLOCKED_QUERY_KEYS.has(key.trim().toLowerCase())) return true;
  }
  return false;
}

function isAllowedYouTubeUrl(parsed: URL, host: string): boolean {
  if (host === 'youtu.be') {
    const id = parsed.pathname.slice(1);
    return VIDEO_ID_RE.test(id) && [...parsed.searchParams.keys()].every((k) => k === 't' || k === 'si');
  }
  if (!YOUTUBE_HOSTS.has(host)) return false;
  if (parsed.pathname === '/watch') {
    const v = parsed.searchParams.get('v') ?? '';
    return VIDEO_ID_RE.test(v);
  }
  const parts = parsed.pathname.split('/').filter(Boolean);
  if (parts.length === 2 && parts[0] === 'shorts' && VIDEO_ID_RE.test(parts[1])) {
    return true;
  }
  if (parts.length === 2 && parts[0] === 'channel' && CHANNEL_ID_RE.test(parts[1])) {
    return true;
  }
  if (parts.length === 1 && HANDLE_RE.test(parts[0])) {
    return true;
  }
  return false;
}

function isAllowedTelegramUrl(parsed: URL): boolean {
  const parts = parsed.pathname.split('/').filter(Boolean);
  if (parts.length === 0 || parts.length > 3) return false;
  if (parts[0].toLowerCase() === 's') {
    if (parts.length < 2 || parts.length > 3) return false;
    const username = parts[1];
    if (!TG_USERNAME_RE.test(username) || TG_RESERVED_PATHS.has(username.toLowerCase())) {
      return false;
    }
    return parts.length === 2 || /^[0-9]+$/.test(parts[2]);
  }
  if (parts.length > 2) return false;
  const username = parts[0];
  if (!TG_USERNAME_RE.test(username) || TG_RESERVED_PATHS.has(username.toLowerCase())) {
    return false;
  }
  return parts.length === 1 || /^[0-9]+$/.test(parts[1]);
}

/**
 * Strictly validate an actual watched YouTube or Telegram HTTPS source link.
 * Rejects custom ports, credentials, redirect/auth paths or query keys, and
 * non-YouTube/Telegram hosts so Igris falls back to its own detail view.
 */
export function validateSourceUrl(rawUrl: unknown): string | null {
  if (typeof rawUrl !== 'string') return null;
  const candidate = rawUrl.trim().replace(/[.,;!?)]+$/, '');
  if (!candidate || /[\u0000-\u001f\u007f]/.test(candidate)) return null;
  // Reject explicit custom ports before URL normalization strips :443 or fails.
  const authority = /^https:\/\/([^/?#]+)/i.exec(candidate)?.[1];
  if (!authority || authority.includes('@') || authority.includes(':')) {
    return null;
  }
  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    return null;
  }
  if (
    parsed.protocol !== 'https:' ||
    parsed.port !== '' ||
    parsed.username ||
    parsed.password ||
    hasBlockedPathOrQuery(parsed)
  ) {
    return null;
  }
  const host = parsed.hostname.toLowerCase();
  if (host === 'youtu.be' || YOUTUBE_HOSTS.has(host)) {
    return isAllowedYouTubeUrl(parsed, host) ? parsed.toString() : null;
  }
  if (TELEGRAM_HOSTS.has(host)) {
    return isAllowedTelegramUrl(parsed) ? parsed.toString() : null;
  }
  return null;
}

/**
 * Return an authentic validated YouTube/Telegram HTTPS source URL embedded on a
 * notification, or null when no exact supported source link exists.
 */
export function extractValidatedSourceUrl(
  notification: Pick<PersonalNotification, 'body' | 'channels'>,
): string | null {
  const sourceApp = String(notification.channels?.source_app || '').toLowerCase();
  const isWatchedSource =
    sourceApp === 'youtube' || sourceApp === 'telegram' || sourceApp === '';
  if (!isWatchedSource) return null;
  const direct = validateSourceUrl(notification.channels?.source_url);
  if (direct) return direct;
  const body = notification.body || '';
  const match = /https:\/\/[^\s<>"')]+/i.exec(body);
  return match ? validateSourceUrl(match[0]) : null;
}

export async function openValidatedSourceUrl(url: string): Promise<boolean> {
  const safe = validateSourceUrl(url);
  if (!safe) return false;
  if (isTauri()) {
    try {
      const { open } = await import('@tauri-apps/plugin-shell');
      await open(safe);
      return true;
    } catch {
      // Fall through to window.open if shell plugin is unavailable.
    }
  }
  if (typeof window !== 'undefined' && typeof window.open === 'function') {
    window.open(safe, '_blank', 'noopener,noreferrer');
    return true;
  }
  return false;
}

export function partitionNotifications(
  notifications: PersonalNotification[],
  dismissedIds: ReadonlySet<string> = new Set(),
): { unread: PersonalNotification[]; seen: PersonalNotification[] } {
  const deduped = [...new Map(notifications.map((n) => [n.id, n])).values()].sort(
    (a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id),
  );
  const unread: PersonalNotification[] = [];
  const seen: PersonalNotification[] = [];
  for (const item of deduped) {
    if (!item.acknowledged) {
      unread.push(item);
    } else if (!dismissedIds.has(item.id)) {
      seen.push(item);
    }
  }
  return { unread, seen };
}

export function normalizeBriefingTimes(times: string[]): string[] {
  const valid = times.map((t) => t.trim()).filter((t) => CLOCK_RE.test(t));
  return [...new Set(valid)].sort().slice(0, 6);
}

/** Format an HH:MM IST slot with an effective local-timezone hint when different. */
export function formatBriefingSlotHint(hhmm: string): string {
  if (!CLOCK_RE.test(hhmm)) return hhmm;
  const [hourStr, minStr] = hhmm.split(':');
  const istMinutes = Number(hourStr) * 60 + Number(minStr);
  const utcDate = new Date(Date.UTC(2026, 0, 1, 0, istMinutes - 330));
  const istLabel = new Intl.DateTimeFormat('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
    timeZone: 'Asia/Kolkata',
  }).format(utcDate);
  const localLabel = new Intl.DateTimeFormat('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
  }).format(utcDate);
  const localOffset = -utcDate.getTimezoneOffset();
  if (localOffset === 330) return `${istLabel} IST`;
  return `${istLabel} IST (${localLabel} local)`;
}

export function loadDismissedNotificationIds(): Set<string> {
  try {
    const raw = localStorage.getItem(DISMISSED_STORAGE_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set();
    return new Set(
      parsed.filter((item): item is string => typeof item === 'string').slice(-MAX_DISMISSED_IDS),
    );
  } catch {
    return new Set();
  }
}

export function saveDismissedNotificationIds(ids: ReadonlySet<string>): void {
  try {
    const bounded = [...ids].slice(-MAX_DISMISSED_IDS);
    localStorage.setItem(DISMISSED_STORAGE_KEY, JSON.stringify(bounded));
  } catch {
    // Non-fatal UI-only preference; SQLite rows remain intact.
  }
}

export function getBriefingTonePreviewSample(tone?: string): string {
  const key = (tone || '').trim().toLowerCase();
  return (
    TONE_PREVIEWS[key] ??
    '1:00 PM IST briefing: 2 unread inbox emails, 1 upcoming event, 2 tasks.'
  );
}
