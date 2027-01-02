import type { ChatMessage } from '../types';

const SWITCH_TOPIC = /^(?:(?:new|different) topic\s*[:,-]?|(?:i meant|i mean|switch topics? to)\s+)\s*/i;
const TOPIC_QUERY = /^(?:(?:and|now)\s+)?(?:what about|how about|(?:tell|show|give) me(?: more)?(?: the)? latest (?:news|updates) (?:about|on|for)|(?:tell|show) me(?: more)? about|(?:explain|describe|research|search for|look up)|(?:what(?:'s| is| are)|who is)\s+(?:the\s+)?(?:latest (?:news|updates)\s+(?:about|on|for)\s+)?|(?:latest (?:news|updates)|(?:release|launch) date)\s+(?:about|on|for|of))\s*/i;
const TOPIC_SUFFIX = /\s+(?:(?:release|launch) date|(?:latest|new|recent) (?:news|updates)|news|updates|details)$/i;
const REFERENCES = /\b(?:it|its|them|their|this|that|these|those|above|previous|same|former|latter|both|there)\b/i;
const FOLLOWUP_ONLY = /^(?:yes|no|why|when|where|which one|what next|what now|what else|more|next|again|go on|continue|today|tomorrow|yesterday|release date|date|price|cost|trailer|cast|summary|details|news|updates)$/i;

export function withoutLocalNotes(messages: readonly ChatMessage[]): ChatMessage[] {
  // Derive the boundary from saved turns too, including pre-upgrade sessions.
  let privateTurn = false;
  return messages.filter(message => {
    if (message.role === 'user') {
      privateTurn = /^(?:(?:hey\s+)?igris[,:!]?\s+)?(?:please\s+)?(?:save|open) note(?:\s|:|$)/i.test(message.content.trim());
    }
    return !privateTurn;
  });
}

export function recentChatContext(messages: readonly ChatMessage[]): ChatMessage[] {
  const context: ChatMessage[] = [];
  const latest = messages[messages.length - 1]?.content ?? '';
  const needsHistory = /\b(earlier|previous|before|history|conversation|above|summari[sz]e|recap)\b/i.test(latest);
  // Always keep the latest request intact. Allow more evidence for explicit recall.
  let remaining = needsHistory ? 12_000 : 3_072;
  for (const message of messages.slice(-32).reverse()) {
    if (!message.content.trim()) continue;
    if (context.length) {
      if (remaining <= 0) break;
      if (message.content.length > remaining) {
        context.push({ ...message, content: `${message.content.slice(0, remaining)}…` });
        break;
      }
    }
    context.push(message);
    if (context.length > 1) remaining -= message.content.length;
  }
  return context.reverse();
}

function topicFromRequest(request: string): string | undefined {
  const text = request.trim().replace(/^(?:hey\s+)?igris(?:[,!:]\s*|\s+)/i, '').replace(/^please\s+/i, '');
  const cue = SWITCH_TOPIC.exec(text) ?? TOPIC_QUERY.exec(text);
  const candidate = (cue ? text.slice(cue[0].length) : text.replace(/^and\s+/i, ''))
    .trim().replace(/^["'“‘]+|[?.!"'”’]+$/g, '').replace(TOPIC_SUFFIX, '').trim();
  if (!candidate || REFERENCES.test(candidate) || FOLLOWUP_ONLY.test(candidate)) return undefined;
  if (!cue && !/^(?:[\p{L}\p{N}][\p{L}\p{N}'’:-]*\s*){1,4}[?!.]*$/u.test(text)) return undefined;
  if (!cue && /^(?:what|when|where|who|why|which|how|can|could|tell|give|open|close|save|show|send|read|list|check|play|pause|stop|start|run|make|go|do|fix|change|update|add|remove|test|use|try|switch|keep|delete|continue|say|answer|respond|repair|redesign|improve)\b/i.test(candidate)) return undefined;
  return candidate.split(/\s+/).length <= 12 ? candidate : undefined;
}

function topicWords(topic: string): Set<string> {
  return new Set(topic.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []);
}

function topicRedirect(request: string, previousRequest: string, topic: string): string {
  const cleaned = request.trim().replace(/[?!.]+$/, '');
  if (!/^(?:(?:and|now)\s+)?(?:what about|how about|and|i meant|i mean)\s+/i.test(cleaned)
      && cleaned.toLowerCase() !== topic.toLowerCase()) return request;
  if (/\b(?:release date|launch date|cast|trailer|plot|news|updates|price)\b/i.test(cleaned)) return request;
  if (/\b(?:news|latest updates)\b/i.test(previousRequest)) return `What is the latest news about ${topic}?`;
  if (/\b(?:release date|launch date|when (?:does|will) .+ (?:release|launch|come out))\b/i.test(previousRequest)) {
    return `What is the release date for ${topic}?`;
  }
  return request;
}

export function scopeChatTopic(messages: readonly ChatMessage[]) {
  let start = 0;
  let subject: string | undefined;
  let subjectRequest = '';
  let latestRequest: string | undefined;
  for (let index = 0; index < messages.length; index++) {
    const message = messages[index];
    if (message.role !== 'user') continue;
    latestRequest = message.content;
    const next = topicFromRequest(message.content);
    const explicitSwitch = SWITCH_TOPIC.test(message.content);
    if (!next) {
      if (explicitSwitch) { start = index; subject = undefined; subjectRequest = ''; }
      continue;
    }
    const old = subject ? topicWords(subject) : null;
    const current = topicWords(next);
    const different = old && ![...current].every((word) => old.has(word))
      && ![...old].every((word) => current.has(word));
    const namedPivot = !old && index > 0 && /^(?:(?:and|now)\s+)?(?:what about|how about)\s+/i.test(message.content.trim());
    if (explicitSwitch || different || namedPivot) {
      start = index;
      latestRequest = subject ? topicRedirect(message.content, subjectRequest, next) : message.content;
      subjectRequest = latestRequest;
    } else subjectRequest = message.content;
    subject = next;
  }
  return { messages: messages.slice(start), latestRequest };
}
