import type { TaskRoutePlan } from './chat-actions';

export const IGRIS_REPLY_STYLE = 'Give the actual result first. Use warm, respectful, understated wit when it fits, never sarcasm at the user’s expense. After the result, ask one short question about a concrete next step that follows from this result. Avoid generic offers, repeated honorifics, and jokes about mistakes or sensitive situations. On serious or failed requests, be plain and ask only about a constructive next step. Respect exact-output requests, and do not add another question when asking for required input or approval.';

export function finishIgrisReply(
  reply: string,
  request: string,
  route: Pick<TaskRoutePlan, 'taskKind' | 'targetAgent' | 'application'>,
  driveInventory: boolean,
): string {
  if (!reply.trim()
    || /\b(?:no follow[- ]?up|(?:just|only) (?:the |a )?(?:number|answer|json|code|yes or no|result)|(?:answer|reply|respond|return|output)(?:\s+with)?\s+only|(?:exact|raw) (?:json|output))\b/i.test(request)
    || /\b(?:approval required|awaiting (?:your )?approval|approve or deny|pending (?:your )?approval|requires (?:your )?approval)\b/i.test(reply)
    || /\b(?:suicide|self[- ]harm|medical emergency|abuse|bereavement)\b/i.test(`${request}\n${reply}`)) return reply;
  const text = reply.trimEnd().replace(
    /(?:^|[.!]\s+|\n+)\s*(?:can i help with anything else|is there anything else(?: i can (?:help with|do for you))?|how else (?:can|may) i (?:help|assist)(?: you)?)\?$/i,
    (closing) => /^[.!]/.test(closing) ? closing[0] : '',
  ).trimEnd();
  if (!text || /\?["'”’)\]*_`]*$/.test(text)) return reply;

  let question = 'Want me to expand on that?';
  if (/\b(?:could not|couldn’t|couldn't|failed|unavailable|unverified|access denied)\b/i.test(text)) {
    question = 'Want me to check what blocked it?';
  } else if (driveInventory) {
    question = 'Shall I spare you the folder maze and narrow this down?';
  } else if (route.targetAgent === 'connectors') {
    question = 'Want me to check a specific connection?';
  } else if (/\bcalendar\b|\b(?:my|any) (?:meetings|appointments)\b/i.test(request)) {
    question = 'Want me to check the next free slot?';
  } else if (route.application === 'Tasks & Reminders') {
    question = 'Want me to check your remaining reminders?';
  } else if (route.targetAgent === 'files') {
    question = 'Want me to check anything else in those files?';
  } else if (route.targetAgent === 'windows' || route.taskKind === 'browser') {
    question = 'What would you like me to do there next?';
  } else if (route.taskKind === 'coding') {
    question = 'Want a quick example to test it?';
  } else if (route.targetAgent === 'research') {
    question = 'Want me to dig into one of those findings?';
  } else if (/\b(?:calculate|solve|times|divided by)\b/i.test(request)) {
    question = 'Want me to show the calculation?';
  }
  return `${text}\n\n${question}`;
}
