import { isEmbedOnlyModel } from './model-capabilities';
import type { ModelInfo } from '../types';

export type ChatActionTarget = 'browser' | 'windows' | 'files';
export type TargetAgent = 'windows' | 'files' | 'research' | 'chat' | 'connectors';
export type TaskKind =
  | 'windows'
  | 'files'
  | 'browser'
  | 'research'
  | 'coding'
  | 'reasoning'
  | 'quick_chat'
  | 'general';

export interface TaskRoutePlan {
  targetAgent: TargetAgent;
  action: 'windows' | 'files' | null;
  runResearch: boolean;
  taskKind: TaskKind;
  application: string;
  model: string;
  reason: string;
}

const WINDOWS_APPS: Array<[RegExp, string]> = [
  [/\bnotepad\b/i, 'Notepad'],
  [/\b(?:calculator|calc)\b/i, 'Calculator'],
  [/\b(?:file\s+explorer|explorer)\b/i, 'File Explorer'],
  [/\b(?:vs\s*code|vscode|visual\s+studio)\b/i, 'VS Code'],
  [/\b(?:windows\s+terminal|terminal|powershell|cmd|command\s+prompt)\b/i, 'Terminal'],
  [/\bspotify\b/i, 'Spotify'],
  [/\bdiscord\b/i, 'Discord'],
  [/\bslack\b/i, 'Slack'],
  [/\b(?:ms\s+paint|paint)\b/i, 'Paint'],
  [/\bsnipping\s+tool\b/i, 'Snipping Tool'],
  [/\btask\s+manager\b/i, 'Task Manager'],
  [/\b(?:control\s+panel|windows\s+settings|settings)\b/i, 'Windows Settings'],
  [/\b(?:microsoft\s+word|word|excel|powerpoint|outlook|onenote)\b/i, 'Office'],
  [/\bchatgpt\b/i, 'ChatGPT'],
  [/\bclaude\b/i, 'Claude'],
  [/\b(?:vlc|obs|steam|whatsapp|telegram|zoom|teams)\b/i, 'Desktop App'],
  [/\b(?:chrome|microsoft\s+edge|edge|firefox)\b/i, 'Browser App'],
];

const WEB_APPS: Array<[RegExp, string]> = [
  [/\b(?:youtube|yt)\b/i, 'YouTube'],
  [/\bgmail\b/i, 'Gmail'],
  [/\bgithub\b/i, 'GitHub'],
  [/\bgoogle(?:\s+(?:docs|sheets|drive|calendar))?\b/i, 'Google'],
  [/\bamazon\b/i, 'Amazon'],
  [/\bwikipedia\b/i, 'Wikipedia'],
  [/\breddit\b/i, 'Reddit'],
  [/\bnotion\b/i, 'Notion'],
  [/\blinear\b/i, 'Linear'],
  [/\bfigma\b/i, 'Figma'],
  [/\bnetflix\b/i, 'Netflix'],
  [/\blinkedin\b/i, 'LinkedIn'],
  [/\b(?:openai|twitter|x\.com|instagram|facebook)\b/i, 'Web App'],
];

const QUESTION_LEAD =
  /^(?:how(?!\s+(?:many|much)\s+(?:files?|folders?|directories)\b)|what(?!\s*(?:'s|\s+is)\s+on\s+(?:my\s+)?(?:screen|desktop)\b)|why|when|where|who|which|can\s+you\s+explain|could\s+you\s+explain|should|is|are|do|does|did|explain|describe)\b/i;
const ACTION_VERB =
  /\b(?:open|launch|start|run|execute|close|quit|exit|kill|focus|switch\s+to|minimize|maximize|resize|move|copy|rename|delete|remove|click|double[- ]?click|right[- ]?click|tap|press|type|write|edit|compose|enter|create|make|save|find|download|scroll|select|like|subscribe|mute|unmute|pause|resume|turn\s+(?:on|off)|toggle|take\s+a?\s*screenshot|screenshot|navigate|visit|go\s+to|search|look\s+up|check|watch|play|fill|submit|browse|increase|decrease|set)\b/i;
const WINDOWS_OPS =
  /\b(?:list|show|check)\s+(?:open\s+)?windows\b|\b(?:minimize|maximize|close|focus)\s+(?:the\s+|this\s+)?(?:active\s+)?(?:window|tab|app)\b|\b(?:take\s+(?:a\s+)?screenshot|screenshot|what(?:'s| is)\s+on\s+(?:my\s+)?screen)\b|\b(?:turn\s+(?:on|off)|toggle)\s+(?:wifi|wi-fi|bluetooth|dark\s+mode|night\s+light)\b|\b(?:set|increase|decrease|mute|unmute)\s+(?:the\s+)?(?:volume|audio|sound|brightness)\b/i;
const URL_OR_DOMAIN =
  /(?:https?:\/\/\S+|localhost:\d+|(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:[/?#]\S*)?)/i;
const BROWSER_CUES =
  /\b(?:website|webpage|web\s*page|web\s+app|browser\s+tab|in\s+chrome|on\s+the\s+web|google\s+search|search\s+google)\b/i;
const INTERFACE_ACTION =
  /^(?:click|double[- ]?click|right[- ]?click|tap|press|type|scroll|navigate|visit|go\s+to|switch\s+to|pause|resume|mute|unmute|like|subscribe|close|minimize|maximize|focus)\b|\b(?:active\s+tab|current\s+window|address\s+bar|start\s+menu|taskbar|desktop\s+icon|full\s*screen|fullscreen|in\s+front\s+of\s+me|on\s+my\s+(?:desktop|laptop|screen))\b/i;
const LOCAL_FILE_TASK =
  /\b(?:create|make|write|save|edit|append|open|delete|rename|move|copy)\s+(?:a\s+|the\s+)?(?:new\s+)?(?:text\s+)?(?:file|folder|directory|note|notes)\b|\b(?:create|make|write|save|open|delete|rename|move|copy)\b[^\n]*\b[\w.-]+\.(?:txt|md|py|json|csv|log|html|pdf)\b/i;
const EXISTING_TEXT_EDIT =
  /\b(?:edit|update|change|modify|replace|append|insert)\b[^\n]*\b(?:file|notes?|[\w.-]+\.(?:txt|md|py|js|ts|json|csv|log|html|toml|ya?ml|ini|cfg))\b|\b(?:add|insert|append|remove|delete)\s+(?:this\s+|the\s+|a\s+)?line\b[^\n]*\b(?:to|in|into|from)\b|\b(?:add|create|make|remove|delete)\s+(?:a\s+|the\s+)?(?:named\s+)?(?:file|folder|subfolder|directory)\b[^\n]*\b(?:in|inside|from)\b/i;

const APP_UPDATE_REQUEST =
  /^(?:(?:update|upgrade)\s+(?:(?:all\s+(?:of\s+)?)?(?:my\s+)?(?:installed\s+|windows\s+|pc\s+|laptop\s+)?)?(?:apps?|applications?|software|programs?|packages?)|(?:update|upgrade)\s+everything\s+on\s+my\s+(?:laptop|pc|computer)|run\s+(?:app\s+updates?|multifunction(?:\.bat)?\s+option\s*2)|use\s+multifunction(?:\.bat)?\s+to\s+(?:update|upgrade)(?:\s+all)?(?:\s+apps?)?|(?:go\s*to|run|open|execute)\s+['"]?C:\\Users\\[^\\\r\n"\']+\\Documents\\Attachments\\Scripts\\Multifunction\.bat['"]?(?:\s+(?:and\s+)?(?:run\s+)?(?:option\s*2|update(?:\s+all)?(?:\s+apps)?))?)[.!]*$/i;
const POLITE_QUESTION_APP_UPDATE =
  /^(?:can|could|would)\s+you\s+(?:please\s+)?(?:(?:update|upgrade)\s+(?:(?:all\s+(?:of\s+)?)?(?:my\s+)?(?:installed\s+|windows\s+|pc\s+|laptop\s+)?)?(?:apps?|applications?|software|programs?|packages?)|(?:update|upgrade)\s+everything\s+on\s+my\s+(?:laptop|pc|computer)|run\s+(?:app\s+updates?|multifunction(?:\.bat)?\s+option\s*2))\?$/i;

const IGRIS_STATUS_SUBJECT = String.raw`(?:the\s+)?(?:igris(?:\s+(?:app|(?:desktop|mobile)(?:\s+app)?))?|(?:this|your)\s+(?:(?:desktop|mobile)\s+)?app)`;
const IGRIS_STATUS_DETAIL = String.raw`(?:(?:new|latest|current)\s+)?(?:updates?|status|(?:build\s+)?version)`;
const WHAT_IS = String.raw`what(?:'?s|\s+is)`;
const IGRIS_STATUS_QUESTION = new RegExp(`^(?:${[
  String.raw`${WHAT_IS}\s+(?:the\s+)?${IGRIS_STATUS_DETAIL}(?:\s+(?:about|on|for|of)\s+${IGRIS_STATUS_SUBJECT})?`,
  String.raw`(?:any(?:\s+new)?|(?:the\s+)?latest)\s+updates?(?:\s+(?:about|on|for)\s+${IGRIS_STATUS_SUBJECT})?`,
  String.raw`${IGRIS_STATUS_DETAIL}\s+(?:about|on|for|of)\s+${IGRIS_STATUS_SUBJECT}`,
  String.raw`(?:(?:${WHAT_IS}|show(?:\s+me)?|tell\s+me)\s+)?${IGRIS_STATUS_SUBJECT}(?:'s)?\s+${IGRIS_STATUS_DETAIL}`,
  String.raw`${WHAT_IS}\s+new\s+(?:in|with)\s+${IGRIS_STATUS_SUBJECT}`,
  String.raw`${WHAT_IS}\s+your\s+(?:current\s+)?(?:build|version)`,
  String.raw`what\s+(?:build|version)\s+(?:of\s+${IGRIS_STATUS_SUBJECT}\s+is\s+this|are\s+you)`,
].join('|')})$`, 'i');

export function isIgrisUpdateStatusRequest(request: string): boolean {
  const question = request.trim().replace(/\s+/g, ' ').replace(/[\u2018\u2019]/g, "'")
    .replace(/^(?:(?:hey|hi|hello)\s+igris(?:[,!:]\s*|\s+)|igris(?:[,!:]\s*|\s+(?=(?:what|any|show|tell)\b)))?(?:please\s+)?/i, '');
  return IGRIS_STATUS_QUESTION.test(question.replace(/[?!. ]+$/, '')) || /^(?:updates?|status)\s*\?+$/i.test(question);
}

export function isAppUpdateRequest(request: string): boolean {
  const text = stripLead(request);
  if (/\b(?:don['’]?t|do\s+not|never|not\s+to|without|what\s+if|suppose|hypothetically|how\s+(?:do|can|to)|explain|microsoft\s+store|ms\s*store|windows\s+store)\b/i.test(text)) {
    return false;
  }
  return APP_UPDATE_REQUEST.test(text) || POLITE_QUESTION_APP_UPDATE.test(request.trim().replace(/^(?:(?:hey|hi|hello)\s+)?(?:jarvis|igris)[,:\s]*/i, ''));
}

export function isWebBlockCommand(request: string): boolean {
  const text = stripLead(request);
  if (/\b(?:don['’]?t|do\s+not|never|not\s+to|without|what\s+if|suppose|hypothetically|how\s+(?:do|can|to)|explain|he\s+said|she\s+said|they\s+said|tutorial|for\s+example)\b/i.test(text) || /["“”'`]/.test(text) || /\?$/.test(text)) {
    return false;
  }
  return /^(?:(?:use\s+(?:my\s+)?(?:web\s*blocker(?:\.ps1)?|web\s+blocking(?:\.ps1)?|hosts(?:\s+file)?)\s+(?:to\s+)?)?(?:block|unblock)\b|(?:remove|delete)\s+\S+\s+from\s+(?:my\s+)?(?:blocked\s+)?(?:websites?|sites?|urls?|domains?|block\s*list)\b)/i.test(text);
}

export function isLocalScriptCommand(request: string): boolean {
  if (isIgrisUpdateStatusRequest(request)) return true;
  const text = stripLead(request);
  if (/\b(?:don['’]?t|do\s+not|never|not\s+to|without|what\s+if|suppose|hypothetically|how\s+(?:do|can|to)|explain|he\s+said|she\s+said|they\s+said|document(?:ed)?|mention(?:ed|s)?|means?|tutorial|for\s+example)\b/i.test(text)) {
    return false;
  }
  // Exact-path create/edit commands (including empty file create) may contain quoted paths/content.
  if (/^(?:create|make|new)\s+(?:an?\s+)?(?:empty\s+)?file\s+(?:"[^"]+"|'[^']+'|[A-Za-z]:\\[^\s]+)(?:\s+(?:with\s+(?:content|text)\s+|containing\s+)|[.!]?$)/i.test(text)) {
    return true;
  }
  if (/^(?:edit\s+(?:the\s+)?file\s+|add\s+(?:the\s+|this\s+)?line\s+|remove\s+(?:the\s+|this\s+)?line\s+|replace\s+)/i.test(text)
    && (text.includes(':\\') || /\b(?:in|to|from)\s+(?:"[^"]+"|'[^']+'|[A-Za-z]:\\[^\s]+)/i.test(text))) {
    return true;
  }
  if (/["“”'`]/.test(text)) {
    return false;
  }
  if (/^(?:(?:list|show|discover|scan|what(?:\s+are)?)\s+(?:all\s+)?(?:my\s+)?(?:local\s+)?scripts?(?:\s+(?:and\s+)?options?)?(?:\s+in\s+[A-Za-z0-9_ .:\\-]+)?|(?:list|show|discover|scan)\s+(?:the\s+)?options?\s+in\s+[A-Za-z0-9_ .-]+\.(?:bat|cmd|ps1))[?.!]*$/i.test(text)) {
    return true;
  }
  if (/^(?:list|show|view|what(?:\s+are)?)\s+(?:all\s+)?(?:my\s+)?(?:saved\s+|local\s+|reviewed\s+)?(?:script\s+)?procedures?[?.!]*$/i.test(text)) {
    return true;
  }
  if (/^(?:dry[- ]?run|simulate|preview|test)\s+(?:(?:the|my)\s+)?(?:app\s+updates?|updat(?:e|ing)\s+(?:all\s+(?:of\s+)?(?:my\s+)?apps?|my\s+apps?)|multifunction(?:\.bat)?\s+option\s*2)[.!?]*$/i.test(text)) {
    return true;
  }
  if (/^(?:list|show|view|check)\s+(?:all\s+)?(?:my\s+)?(?:background\s+|recent\s+)?jobs?[?.!]*$/i.test(text)
    || /^(?:job\s+status|status\s+of\s+job)\s+[a-f0-9]{6,32}[?.!]*$/i.test(text)
    || /^(?:cancel|stop|abort)\s+job\s+[a-f0-9]{6,32}[.!?]*$/i.test(text)) {
    return true;
  }
  if (/^(?:show|list|what|which)\s+(?:my\s+)?(?:websites?|sites?|urls?)\s+(?:are\s+)?blocked[?.!]*$/i.test(text)
    || /^(?:show|list)\s+(?:my\s+)?blocked\s+(?:websites?|sites?|urls?)[.!?]*$/i.test(text)) {
    return true;
  }
  if (/^(?:check(?:\s+for)?|list|show)\s+(?:available\s+)?(?:app|application|software|program|winget|linux(?:\s+\w+)?)\s+updates?[?.!]*$/i.test(text)
    || /^(?:dry[- ]?run|simulate|preview|test)\s+(?:(?:the|my)\s+)?linux\s+(?:package|app)\s+updates?[.!?]*$/i.test(text)
    || /^(?:update|upgrade)\s+(?:all\s+(?:of\s+)?(?:my\s+)?|my\s+)?(?:winget|linux)\s+(?:apps?|applications?|software|programs?|packages?)[.!?]*$/i.test(text)
    || /^run\s+winget\s+(?:updates?|upgrade|update)(?:\s+--?all)?[.!?]*$/i.test(text)
    || /^(?:update|upgrade)\s+(?:all\s+(?:of\s+)?(?:my\s+)?)?(?:microsoft\s+store|ms\s*store|windows\s+store)\s+apps?[.!?]*$/i.test(text)) {
    return true;
  }
  if (/^(?:(?:find|locate|search\s+for)\s+(?:a\s+|the\s+|my\s+)?scripts?\s+(?:to|for|that)\s+|which\s+scripts?\s+(?:can\s+|does\s+)?|do\s+i\s+have\s+(?:a\s+)?scripts?\s+(?:to|for|that)\s+).+[?.!]*$/i.test(text)) {
    return true;
  }
  if (isWebBlockCommand(request)) {
    return true;
  }
  if (/^(?:clean|wipe|clear)\s+(?:free\s+space|user\s+temp|windows\s+temp|thumbnail\s+cache)\b/i.test(text)
    || /^download\s+(?:this\s+|the\s+)?(?:youtube|yt)\s+video\b/i.test(text)) {
    return true;
  }
  return /^(?:run|execute|start)\s+(?:script|multifunction|free\s+space\s+cleaner|yt\s+video\s+downloader|web\s+blocking|web\s*blocker|under\s+review)\b/i.test(text);
}

export function isDirectWatchCommand(request: string): boolean {
  const text = stripLead(request);
  if (/\b(?:don['’]?t|do\s+not|never|not\s+to|no\s+longer|without|stop\s+(?:notifying|alerting|pinging|updating)|what\s+if|suppose|hypothetically|maybe|might|could\s+i|should\s+i|would\s+you|how\s+(?:do|can|to)|for\s+example)\b/i.test(text)) {
    return false;
  }
  if (/^(?:list|show|view)(?:\s+all)?(?:\s+my)?(?:\s+(?:youtube|telegram|whatsapp|instagram|activity|tracking))?\s+(?:watches|tracking(?:\s+targets)?)[?.!]*$/i.test(text)) {
    return true;
  }
  if (/^(?:pause|resume|unpause|remove|delete|stop|cancel)(?:\s+(?:the|my))?(?:\s+(?:youtube|telegram|whatsapp|instagram|activity))?\s+watch\s+[a-f0-9]{6,32}[?.!]*$/i.test(text)) {
    return true;
  }
  if (/^(?:pause|resume|unpause|stop|remove|delete|cancel)\s+(?:youtube|telegram(?:\s+(?:channel|sender))?|whatsapp|instagram)\s+watch\s+(?:for\s+)?.+[?.!]*$/i.test(text)) {
    return true;
  }
  if (/^(?:pause|resume|unpause|stop)\s+watching\s+.+\s+on\s+(?:youtube|telegram|whatsapp|instagram)[?.!]*$/i.test(text)) {
    return true;
  }
  if (/^(?:pause|resume|unpause|stop)\s+watching\s+\S+[?.!]*$/i.test(text)
    && /\byoutube\b|youtube\.com|t\.me|telegram\.me|@[\w.-]{3,30}|UC[A-Za-z0-9_-]{22}/i.test(text)) {
    return true;
  }
  if (/^unwatch\s+\S+[?.!]*$/i.test(text)
    && /\byoutube\b|youtube\.com|@[\w.-]{3,30}|UC[A-Za-z0-9_-]{22}/i.test(text)) {
    return true;
  }
  if (/\?$/.test(text)) return false;
  const watchIntent = /^(?:(?:please|kindly)\s+)?(?:notify|alert|ping|tell|let|update)\s+me\b|\bon\s+telegram\b.*\b(?:notify|alert|ping|tell|let|update)\s+me\b|\b(?:add|create|set)\s+(?:an?\s+)?(?:(?:youtube|telegram|whatsapp|instagram)(?:\s+(?:channel|sender))?\s+)?(?:activity\s+)?watch\b|\bwatch\s+(?:@[\w.-]{3,30}|https:\/\/(?:www\.|m\.)?youtube\.com\/|https:\/\/(?:t|telegram)\.me\/|UC[A-Za-z0-9_-]{22}|my\s+(?:youtube\s+)?(?:account|channel|subscriptions)\b|all\s+(?:my\s+)?(?:youtube\s+)?subscriptions\b)|\bwatch\s+.+\s+on\s+(?:telegram|whatsapp|instagram)\b/i.test(text);
  const mentionsSupportedSource = /\byoutube\b|youtu\.be|youtube\.com|\buploads?\b|\bsubscriptions?\b|\btelegram\b|https:\/\/(?:t|telegram)\.me\/|\bwhatsapp\b|\binstagram\b/i.test(text);
  return watchIntent && mentionsSupportedSource;
}
const LAPTOP_FILES_SHARE_TASK =
  /\b(?:see|show|list|browse|find|search|check|read|access|inspect|count|tell|bring|look\s+(?:in|inside|at))\b[^\n]*\b(?:files?|folders?|directories|directory|subfolders?|desktop|documents|downloads|pictures|laptop|computer)\b|\b(?:how\s+(?:many|much)|tell|list|count)\s+(?:the\s+)?(?:folders?|files?|directories)\b|\b(?:check|open|list|read|find|inspect|bring|copy|move|delete|rename)\b[^\n]*(?:[A-Za-z]:\\|~\/)|\b(?:send|email|mail|share|forward)\b[^\n]*(?:\bto\s+\S+|\b[\w.-]+@[\w.-]+\.\w+)/i;
const RESEARCH_CUES =
  /^(?:deep\s+research\b|research\b|deep\s+dive\b|(?:search|check|summarize|find)\s+(?:across\s+)?(?:my\s+)?(?:emails?|inbox|messages?|notes?|drive|documents?|knowledge\s+base)\b)/i;
const PURE_MATH_OR_DIRECT_CALC =
  /^(?:calculate|compute|evaluate|solve|simplify)\b|\b(?:without\s+(?:opening|using)\s+(?:the\s+)?calculator|don'?t\s+open\s+calculator)\b|^[\d\s()+\-*/.^%×÷=]+$/i;
const EXPLICIT_DESKTOP_UI_OP =
  /\b(?:open|launch|start|click|tap|press|focus)\b[^\n]*\b(?:calculator|calc)\b|\bin\s+(?:the\s+)?(?:calculator|calc)\b/i;
const CODING_CUES =
  /```|\b(?:function|class|def|import|const|let|async|await|bug|stack\s*trace|traceback|typescript|javascript|python|sql|regex|api\s+endpoint|compile|refactor|debug|unit\s+test|vitest|pytest)\b/i;
const REASONING_CUES =
  /\b(?:compare|contrast|trade-?off|architect|design|analyze|analyse|prove|derive|step\s+by\s+step|pros\s+and\s+cons|strategy|plan|why\s+does|evaluate)\b/i;
const TASK_REMINDER_CUES =
  /\b(?:remind\s+me|set\s+a?\s*reminder|add\s+(?:a\s+)?(?:task|reminder)|(?:pending|remaining|active)\s+tasks?|my\s+(?:tasks?|reminders?)|(?:complete|finish|delete|remove|purge|permanently\s+delete)\s+(?:the\s+)?(?:task|reminder)|mark\s+[^\n]+\s+done|(?:don['’]?t|do\s+not|stop)\s+(?:updating\s+me|update\s+me|(?:giving|give|sending|send)\s+me\s+updates)|(?:mute|unmute|resume)\s+(?:\w+\s+){0,3}updates|muted\s+updates)\b/i;

function isActivityWatch(text: string): boolean {
  if (/\b(?:list|show|stop|pause|resume|unpause|remove|cancel)\b[^\n]*\b(?:activity watches|watches|watch alerts|tracking targets)\b/i.test(text)) return true;
  if (/^(?:pause|resume|unpause|stop)\s+watching\b/i.test(text) && /\byoutube|telegram|whatsapp|instagram|@|UC[A-Za-z0-9_-]{22}|t\.me/i.test(text)) return true;
  if (/^(?:pause|resume|unpause|remove|delete|stop|cancel)\s+(?:youtube|telegram(?:\s+(?:channel|sender))?|whatsapp|instagram)\s+watch\b/i.test(text)) return true;
  return /\b(?:notify|alert|ping|tell|let|update|message)\s+me\b|\b(?:add|create|set)\s+(?:an?\s+)?(?:(?:youtube|telegram|whatsapp|instagram)(?:\s+(?:channel|sender))?\s+)?(?:activity\s+)?watch\b|\bwatch\b[^\n]*\b(?:for\s+(?:new|updates?|uploads?|posts?|messages?)|on\s+(?:telegram|whatsapp|instagram))\b/i.test(text)
    && /\b(?:youtube|telegram|whatsapp|instagram|channel|posts?|uploads?|messages?)\b|youtu\.be|t\.me/i.test(text);
}

const CONNECTOR_SOURCE =
  /\b(?:g\s?mail|inbox|e-?mails?|mailbox|mails?|google drive|google calendar|calendar|appointments?|meetings?|my drive|my schedule|my events|my documents|my notes|hacker news|connected sources|connectors?|data sources?)\b/i;
const CONNECTOR_STATUS =
  /\b(?:access to|access my|access the|access gmail|have access|can you access|connected|attached|linked|available connectors|sync status|which connectors|what connectors|list (?:my )?connectors)\b/i;
const READ_REQUEST =
  /\b(?:read|find|check|search|list|show|summari[sz]e|look up|fetch|get|latest|recent|unread|today|tomorrow|upcoming|next|last|when|what(?:'s| is| are)|who|any|how many|did i|do i|tell me)\b/i;
const DESKTOP_REQUEST =
  /^(?:windows\s*:|browser\s*:|(?:use|in) (?:the )?browser\b)|\b(?:open|launch|click|type|send|compose|reply|forward|delete|schedule a|create|move|download|upload|edit|share|write|mark as)\b/i;

function connectorIntent(text: string): 'connectors' | 'research' | null {
  text = normalizeConnectorQuery(text);
  const driveRequest = /\b(?:in|on|from|my|google)\s+drive\b/i.test(text);
  const readDriveFile = driveRequest && /\b(?:tell|read|extract|number|contents?|inside|summari[sz]e|see|what)\b/i.test(text)
    && !/\b(?:send|share|delete|move|upload|edit|write|forward)\b/i.test(text);
  if (readDriveFile) return 'research';
  if ((!CONNECTOR_SOURCE.test(text) && !driveRequest) || DESKTOP_REQUEST.test(text)) return null;
  if (/^(?:how (?:do|can|to)|explain|what is (?:a |an )?(?:gmail|google drive|google calendar)\s*\??$)/i.test(text)) return null;
  if (/\b(?:what(?:'s| is| are)? (?:in|inside|there)|contents?|what.*contain|tell.*(?:there|inside)|summari[sz]e.*connectors)\b/i.test(text)) return 'research';
  if (/\b(?:check|show|list|which|what)\s+(?:all\s+)?(?:my\s+)?(?:connectors|data sources)\b/i.test(text)) return 'connectors';
  if (CONNECTOR_STATUS.test(text) || /^access\b/i.test(text)) return 'connectors';
  return READ_REQUEST.test(text) || /\b(?:tell|see|look|show)\b/i.test(text) ? 'research' : null;
}

export function connectorFollowup(request: string, previousRequest?: string): string {
  const text = normalizeConnectorQuery(request);
  if (!previousRequest || connectorIntent(text) || DESKTOP_REQUEST.test(text)) return request;
  if (/^(?:(?:ok|yes)[, ]+)?(?:what(?:'s| is| are)? (?:there|inside|in (?:it|there|them))|show (?:me )?(?:them|it|those)|tell (?:me )?(?:what(?:'s| is) (?:there|inside)|more(?: about (?:it|them))?)|read (?:them|it)|summari[sz]e (?:them|it)|and tomorrow)[?!.]*$/i.test(text.trim())
    && connectorIntent(stripLead(previousRequest))) {
    return `${text}\nRegarding the connected data in my previous request: ${previousRequest}`;
  }
  return request;
}

export function normalizeConnectorQuery(request: string): string {
  return request.replace(/\bcal[ae]nd[ae]r\b/gi, 'calendar')
    .replace(/\btom{1,2}or{1,2}ow\b/gi, 'tomorrow')
    .replace(/\bwhats\b/gi, "what's");
}

export function driveInventoryRequest(request: string): { path: string; depth: number } | null {
  const text = stripLead(normalizeConnectorQuery(request)).replace(/[?.]+$/, '');
  const match = /^(?:(?:list|show)(?: me)? (?:all )?(?:files|folders|contents|files and folders)(?: (?:in|of))?|(?:can you )?see what(?:'s| is) in|what(?:'s| is) in)\s+(?:(?:my |google )?drive)(?:\s*\/\s*(.+?)|\s+folder\s+(.+?))?(\s+(?:and|including) (?:all )?(?:its )?subfolders)?$/i.exec(text);
  if (!match) return null;
  return { path: (match[1] ?? match[2] ?? '').trim(), depth: match[3] ? 3 : 1 };
}

function stripLead(request: string): string {
  return request
    .trim()
    .replace(/^(?:(?:hey|hi|hello)\s+)?(?:jarvis|igris)[,:\s]*/i, '')
    .replace(/^(?:please|kindly|(?:can|could|would)\s+you)\s+/i, '')
    .trim();
}

function detectLabel(text: string, entries: Array<[RegExp, string]>): string {
  for (const [pattern, label] of entries) {
    if (pattern.test(text)) return label;
  }
  return '';
}

function parseParamSize(modelId: string): number {
  const m = modelId.toLowerCase().match(/(?:^|[:\-_])(\d+(?:\.\d+)?)b(?:[:\-_]|$)/);
  return m ? parseFloat(m[1]) : 0;
}

function scoreModelForTask(
  modelId: string,
  taskKind: TaskKind,
  defaultModel: string,
): number {
  const lower = modelId.toLowerCase();
  const size = parseParamSize(modelId);
  let score = modelId === defaultModel ? 1 : 0;

  const isCoder = /(?:coder|code|deepseek|codellama)/.test(lower);
  const isThinking = /(?:qwen3\.5|qwen3|qwq|r1|o1-|o3-|o4-)/.test(lower);
  const isToolTuned = /(?:hermes|instruct|qwen3|llama3|gpt-|claude-)/.test(lower);

  if (taskKind === 'windows' || taskKind === 'browser' || taskKind === 'files') {
    if (isToolTuned) score += 6;
    if (lower.includes('qwen3')) score += 6;
    else if (lower.includes('hermes')) score += 2;
    score += size >= 7 ? 2 : size > 0 ? 1 : 0;
  } else if (taskKind === 'coding') {
    if (isCoder) score += 10;
    if (size >= 7) score += 4;
    if (isToolTuned) score += 2;
  } else if (taskKind === 'reasoning' || taskKind === 'research') {
    if (isThinking) score += 8;
    score += size >= 7 ? 4 : size >= 4 ? 2 : 0;
  } else if (taskKind === 'quick_chat') {
    if (size > 0 && size <= 4.5) score += 8;
    else if (size > 0 && size <= 9) score += 3;
    if (/(?:flash|mini|haiku|nano)/.test(lower)) score += 6;
  } else if (size >= 4) {
    score += 2;
  }

  return score;
}

export function selectModelForTask(
  taskKind: TaskKind,
  models: ModelInfo[],
  defaultModel: string,
): string {
  const candidates = models
    .map((m) => m.id)
    .filter((id) => Boolean(id) && !isEmbedOnlyModel(id));

  if (candidates.length === 0) return defaultModel;

  let best = candidates[0];
  let bestScore = -Infinity;
  let bestSize = taskKind === 'quick_chat' ? Infinity : -Infinity;

  for (const id of candidates) {
    const score = scoreModelForTask(id, taskKind, defaultModel);
    const size = parseParamSize(id) || (taskKind === 'quick_chat' ? 999 : 0);
    const betterSize =
      taskKind === 'quick_chat' ? size < bestSize : size > bestSize;
    if (score > bestScore || (score === bestScore && betterSize)) {
      best = id;
      bestScore = score;
      bestSize = size;
    }
  }

  return best || defaultModel;
}

export function chatActionTarget(request: string): ChatActionTarget | null {
  const text = stripLead(request);
  if (!text) return null;
  if (isAppUpdateRequest(request) || isLocalScriptCommand(request)) return null;
  if (isActivityWatch(text) || (TASK_REMINDER_CUES.test(text) && !/\b(?:file|folder|window|browser|chrome)\b/i.test(text))) {
    return null;
  }

  if (
    /^(?:windows\s*:|on (?:my )?(?:windows(?: pc)?|desktop|laptop)\b|use (?:my )?(?:windows(?: pc)?|desktop)\b)/i.test(
      text,
    )
  ) {
    return 'windows';
  }
  if (
    /^(?:browser\s*:|(?:use|in) (?:the )?browser\b)/i.test(text)
  ) {
    return 'browser';
  }

  if (ACTION_VERB.test(text) && /\b(?:taskbar|start menu|desktop icon|installed app|desktop app|windows app|native app)\b|\b(?:open|launch|start)\s+[\w -]+?\s+app\b/i.test(text)
    && !/\b(?:website|web app|in (?:(?:the|my) )?browser)\b/i.test(text)) {
    return 'windows';
  }

  if (connectorIntent(text) || RESEARCH_CUES.test(text)) {
    return null;
  }

  if (!QUESTION_LEAD.test(text) && EXISTING_TEXT_EDIT.test(text)) return 'files';

  if (
    LAPTOP_FILES_SHARE_TASK.test(text) &&
    (!QUESTION_LEAD.test(text) || /^(?:what|which|how many)\b/i.test(text)) &&
    detectLabel(text, WINDOWS_APPS) === '' &&
    !/\bgoogle\s+drive\b|\bmy\s+drive\b|\bgmail\b|\binbox\b/i.test(text)
  ) {
    return 'files';
  }

  if (/^(?:what|which|how many)\b.*\b(?:files?|folders?|subfolders?)\b.*(?:[a-z]:\\|~\/|\b(?:desktop|downloads|folder|directory)\b)/i.test(text)) {
    return 'files';
  }

  if (PURE_MATH_OR_DIRECT_CALC.test(text) && !EXPLICIT_DESKTOP_UI_OP.test(text)) {
    return null;
  }

  if (QUESTION_LEAD.test(text)) return null;

  if (LOCAL_FILE_TASK.test(text)) {
    return 'windows';
  }

  if (
    (URL_OR_DOMAIN.test(text) && (!/\s/.test(text) || ACTION_VERB.test(text))) ||
    (ACTION_VERB.test(text) && (BROWSER_CUES.test(text) || detectLabel(text, WEB_APPS) !== ''))
  ) {
    return 'browser';
  }

  if (
    WINDOWS_OPS.test(text) || INTERFACE_ACTION.test(text) ||
    (detectLabel(text, WINDOWS_APPS) !== '' && ACTION_VERB.test(text))
  ) {
    return 'windows';
  }

  if (
    /^(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?[a-z0-9][a-z0-9 .+-]{1,40}(?:\s*(?:,|;|\b(?:and|then|to)\b)\s*.*)?[.!?]*$/i.test(text) &&
    !/\b(?:a\s+new\s+chat|new\s+conversation|conversation|chat|session|question|topic)\b/i.test(text)
  ) {
    return 'windows';
  }

  return null;
}

export function planChatTask(
  request: string,
  options: {
    actionMode: ChatActionTarget | 'auto';
    autoSwitch: boolean;
    deepResearch: boolean;
    models: ModelInfo[];
    currentModel: string;
  },
): TaskRoutePlan {
  const text = stripLead(request);
  const { actionMode, autoSwitch, deepResearch, models, currentModel } = options;

  let taskKind: TaskKind = 'general';
  let targetAgent: TargetAgent = 'chat';
  let application = 'General';

  const explicitAction =
    actionMode !== 'auto' ? actionMode : chatActionTarget(request);

  if (actionMode === 'auto' && isAppUpdateRequest(request)) {
    return {
      targetAgent: 'chat',
      action: null,
      runResearch: false,
      taskKind: 'quick_chat',
      application: 'App Updates',
      model: currentModel,
      reason: 'App Updates → Multifunction.bat Option 2',
    };
  }

  if (actionMode === 'auto' && isIgrisUpdateStatusRequest(request)) {
    return {
      targetAgent: 'chat',
      action: null,
      runResearch: false,
      taskKind: 'quick_chat',
      application: 'Igris Status',
      model: currentModel,
      reason: 'Running Igris build',
    };
  }

  if (actionMode === 'auto' && !isAppUpdateRequest(request) && !isLocalScriptCommand(request) && (TASK_REMINDER_CUES.test(text) || isActivityWatch(text)) && !explicitAction) {
    return {
      targetAgent: 'chat',
      action: null,
      runResearch: false,
      taskKind: 'quick_chat',
      application: 'Tasks & Reminders',
      model: autoSwitch ? selectModelForTask('quick_chat', models, currentModel) : currentModel,
      reason: `Tasks & Reminders → Chat`,
    };
  }

  const connector = actionMode === 'auto' ? connectorIntent(text) : null;
  if (connector === 'connectors') {
    targetAgent = 'connectors';
    application = 'Data Sources';
  } else if (explicitAction === 'files') {
    taskKind = 'files';
    targetAgent = 'files';
    application = 'Laptop Files';
  } else if (explicitAction === 'windows') {
    taskKind = 'windows';
    targetAgent = 'windows';
    application =
      detectLabel(text, WINDOWS_APPS) ||
      (LOCAL_FILE_TASK.test(text) ? 'Files & Desktop' : 'Windows Desktop');
  } else if (explicitAction === 'browser') {
    taskKind = 'browser';
    targetAgent = 'windows';
    application = detectLabel(text, WEB_APPS) || 'Desktop Browser';
  } else if (connector === 'research' || deepResearch || (autoSwitch && RESEARCH_CUES.test(text))) {
    taskKind = 'research';
    targetAgent = 'research';
    application = 'Knowledge Base';
  } else if (CODING_CUES.test(text)) {
    taskKind = 'coding';
    targetAgent = 'chat';
    application = 'Code';
  } else if (REASONING_CUES.test(text) || text.split(/\s+/).length >= 30) {
    taskKind = 'reasoning';
    targetAgent = 'chat';
    application = 'Reasoning';
  } else if (text.split(/\s+/).filter(Boolean).length <= 8) {
    taskKind = 'quick_chat';
    targetAgent = 'chat';
    application = 'Quick Chat';
  }

  const chosenModel = autoSwitch && targetAgent !== 'connectors'
    ? selectModelForTask(taskKind, models, currentModel)
    : currentModel;

  const agentLabel =
    targetAgent === 'windows'
      ? 'Windows Operator'
      : targetAgent === 'files'
        ? 'Files & Share Agent'
        : targetAgent === 'research'
          ? 'Deep Research'
          : targetAgent === 'connectors' ? 'Sync status' : 'Chat';

  return {
    targetAgent,
    action: targetAgent === 'windows' || targetAgent === 'files' ? targetAgent : null,
    runResearch: targetAgent === 'research',
    taskKind,
    application,
    model: chosenModel,
    reason: `${application} → ${agentLabel}${chosenModel ? ` · ${chosenModel}` : ''}`,
  };
}
