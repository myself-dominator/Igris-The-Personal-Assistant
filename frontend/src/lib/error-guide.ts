export type ErrorArea =
  | 'chat'
  | 'research'
  | 'agent'
  | 'speech'
  | 'tts'
  | 'connector'
  | 'tool';

export interface ErrorContext {
  area?: ErrorArea;
  model?: string;
  agentName?: string;
}

export interface ExplainedError {
  title: string;
  detail: string;
  cause: string;
  fix: string;
}

function rawErrorMessage(err: unknown): string {
  if (typeof err === 'string') return err.trim();
  if (err instanceof Error) return err.message.trim();
  if (err && typeof err === 'object') {
    const rec = err as Record<string, unknown>;
    if (typeof rec.detail === 'string') return rec.detail.trim();
    if (typeof rec.message === 'string') return rec.message.trim();
    if (typeof rec.error === 'string') return rec.error.trim();
  }
  return String(err ?? '').trim();
}

export async function extractHttpError(
  response: Response,
  fallbackPrefix: string,
): Promise<Error> {
  let detail = '';
  try {
    const text = await response.text();
    if (text) {
      try {
        const parsed = JSON.parse(text) as Record<string, unknown>;
        const candidate = parsed.detail ?? parsed.message ?? parsed.error;
        if (typeof candidate === 'string') {
          detail = candidate.trim();
        } else if (candidate && typeof candidate === 'object') {
          const inner = (candidate as Record<string, unknown>).message;
          detail = typeof inner === 'string' ? inner.trim() : JSON.stringify(candidate);
        }
      } catch {
        detail = text.trim().slice(0, 300);
      }
    }
  } catch {
    // Response body could not be read; rely on HTTP status code below.
  }
  const msg = detail
    ? `${fallbackPrefix} (${response.status}): ${detail}`
    : `${fallbackPrefix}: HTTP ${response.status}`;
  return new Error(msg);
}

export function explainError(
  err: unknown,
  context: ErrorContext = {},
): ExplainedError {
  const raw = rawErrorMessage(err) || 'Unknown error';
  const lower = raw.toLowerCase();
  const modelLabel = context.model ? ` "${context.model}"` : '';

  if (lower.includes('pick a model first')) {
    return {
      title: 'No chat model selected',
      detail: raw,
      cause: 'No active local or cloud model is currently selected to process your message.',
      fix: 'Open the model picker (Ctrl/Cmd+K) and choose an installed model, or enable Ollama and refresh Settings.',
    };
  }

  if (
    lower.includes('failed to fetch') ||
    lower.includes('networkerror') ||
    lower.includes('econnrefused') ||
    lower.includes('connection refused') ||
    lower.includes('load failed') ||
    lower.includes('could not reach the openjarvis api')
  ) {
    return {
      title: 'Cannot connect to backend server',
      detail: raw,
      cause: 'The OpenJarvis API server or local inference runtime is offline, unreachable, or bound to a different port.',
      fix: 'Start or restart the server (`jarvis serve --host 127.0.0.1 --port 8000`) and verify the API URL in Settings.',
    };
  }

  if (lower.includes('11434') || (lower.includes('ollama') && (lower.includes('connect') || lower.includes('down') || lower.includes('unreachable')))) {
    return {
      title: 'Ollama runtime is unreachable',
      detail: raw,
      cause: 'The local Ollama daemon is not running on port 11434 or crashed while loading the model.',
      fix: 'Start Ollama (`ollama serve`), verify your models with `ollama list`, and retry.',
    };
  }

  if (lower.includes('not set up') && (lower.includes('operator') || context.area === 'agent')) {
    const who = context.agentName || 'Target operator agent';
    return {
      title: `${who} is not configured`,
      detail: raw,
      cause: `${who} does not exist yet or is archived/disabled in Managed Agents.`,
      fix: 'Open the Agents page to create/enable the operator agent, or switch Action target back to Auto.',
    };
  }

  if (
    lower.includes('does not support generate') ||
    ((lower.includes('embed') || (context.model ?? '').toLowerCase().includes('embed')) &&
      (lower.includes('support') || lower.includes('400') || lower.includes('generate')))
  ) {
    return {
      title: 'Embedding model selected for chat',
      detail: raw,
      cause: `Model${modelLabel} is an embedding-only model and cannot generate chat replies.`,
      fix: 'Select a generative chat model (for example `qwen3.5:4b` or `hermes3:8b`) via the model picker or keep Auto Switch on.',
    };
  }

  if (
    (lower.includes('model') && (lower.includes('not found') || lower.includes('missing') || lower.includes('unknown'))) ||
    /\bpull\b/.test(lower)
  ) {
    return {
      title: 'Selected model is not installed or loaded',
      detail: raw,
      cause: `The configured model${modelLabel} could not be found in your local Ollama library or configured provider.`,
      fix: `Run \`ollama pull ${context.model || '<model>'}\` in a terminal, or pick an already installed model via Ctrl/Cmd+K.`,
    };
  }

  if (
    lower.includes('timed out') ||
    lower.includes('timeout') ||
    lower.includes('etimedout') ||
    /\b504\b/.test(lower)
  ) {
    return {
      title: 'Request timed out',
      detail: raw,
      cause: 'The model, tool, or server took longer than the allowed timeout (often during cold model startup or heavy context).',
      fix: 'Retry once the model warms up, reduce Max Tokens, or switch to a faster model like `qwen3.5:4b`.',
    };
  }

  if (
    /\b401\b|\b403\b/.test(lower) ||
    lower.includes('unauthorized') ||
    lower.includes('forbidden') ||
    lower.includes('invalid api key') ||
    lower.includes('authentication failed') ||
    lower.includes('notallowederror')
  ) {
    if (lower.includes('notallowederror') || context.area === 'speech') {
      return {
        title: 'Microphone permission denied',
        detail: raw,
        cause: 'Browser or Windows privacy settings blocked microphone access for OpenJarvis.',
        fix: 'Allow microphone permission in the browser site settings and Windows Privacy & Security -> Microphone, then try again.',
      };
    }
    return {
      title: 'Authentication or permission failed',
      detail: raw,
      cause: 'The API key, OAuth token, or server session token is missing, invalid, or expired.',
      fix: 'Re-enter your API key in Settings or reconnect the account in Data Sources, then retry.',
    };
  }

  if (/\b429\b/.test(lower) || lower.includes('too many requests') || lower.includes('rate limit') || lower.includes('quota')) {
    return {
      title: 'Rate limit or quota exceeded',
      detail: raw,
      cause: 'The remote API provider throttled requests or your API credits/quota reached the limit.',
      fix: 'Wait 30-60 seconds before retrying, or switch to a local Ollama model with no cloud rate limit.',
    };
  }

  if (lower.includes('database is locked') || (lower.includes('sqlite') && lower.includes('lock'))) {
    return {
      title: 'Local database is temporarily locked',
      detail: raw,
      cause: 'A background sync, indexer, or duplicate OpenJarvis process is holding the SQLite write lock.',
      fix: 'Wait a few seconds for syncing to finish and retry. If it persists, close duplicate `jarvis` processes.',
    };
  }

  if (
    context.area === 'speech' ||
    context.area === 'tts' ||
    lower.includes('speech synthesis') ||
    lower.includes('transcription') ||
    lower.includes('playback failed') ||
    lower.includes('microphone')
  ) {
    return {
      title: context.area === 'tts' || lower.includes('synthesis') || lower.includes('playback')
        ? 'Voice output failed'
        : 'Voice input failed',
      detail: raw,
      cause: 'The speech backend (`kokoro` / `whisper`) or audio device could not process the audio stream.',
      fix: 'Check that your audio input/output device is connected, verify speech health in Settings, and retry.',
    };
  }

  if (lower.includes('no response was generated')) {
    return {
      title: 'No response returned by model',
      detail: raw,
      cause: 'The generation stream ended without producing output tokens (usually due to model crash, out-of-memory, or stopped stream).',
      fix: 'Try resending the prompt, check System Logs for backend errors, or switch to a lighter local model.',
    };
  }

  if (/\b400\b|\b422\b/.test(lower) || lower.includes('validation')) {
    return {
      title: 'Invalid request parameters',
      detail: raw,
      cause: 'The server rejected the payload due to unsupported model parameters, malformed input, or missing required fields.',
      fix: 'Verify the selected model supports chat completions and reset custom temperature/max-token values if modified.',
    };
  }

  if (/\b404\b/.test(lower) || lower.includes('not found')) {
    return {
      title: 'Requested resource or endpoint not found',
      detail: raw,
      cause: 'The target API endpoint, agent, or connector ID does not exist on the running server.',
      fix: 'Restart the OpenJarvis backend so frontend and server versions match, and verify your configured API base URL.',
    };
  }

  if (/\b500\b|\b502\b|\b503\b/.test(lower)) {
    return {
      title: 'Server or upstream engine error',
      detail: raw,
      cause: 'An unexpected exception occurred inside the OpenJarvis backend or its upstream inference engine.',
      fix: 'Open System Logs for the exact traceback, ensure Ollama/inference engine is healthy, and restart `jarvis serve`.',
    };
  }

  if (context.area === 'connector') {
    return {
      title: 'Data source sync or connection failed',
      detail: raw,
      cause: 'The connector could not authenticate, read the local folder path, or reach the external service.',
      fix: 'Check credentials, OAuth setup, or local path permissions for this source, then click Sync Now or reconnect.',
    };
  }

  if (context.area === 'tool') {
    return {
      title: 'Tool execution failed',
      detail: raw,
      cause: 'The agent tool returned an error while interacting with the requested app, file, or external resource.',
      fix: 'Inspect the tool arguments and result above, confirm the target app/path is accessible, and retry.',
    };
  }

  return {
    title: 'Request failed',
    detail: raw,
    cause: 'An unexpected runtime, network, or model error interrupted this operation.',
    fix: 'Retry once, inspect System Logs for more context, and verify the backend server and selected model are running.',
  };
}

export function formatErrorMarkdown(err: unknown, context: ErrorContext = {}): string {
  const info = explainError(err, context);
  return [
    `Error: ${info.title}`,
    '',
    `- **What happened:** ${info.detail}`,
    `- **What caused it:** ${info.cause}`,
    `- **How to fix:** ${info.fix}`,
  ].join('\n');
}

export function formatErrorText(err: unknown, context: ErrorContext = {}): string {
  const info = explainError(err, context);
  return `${info.title} (${info.detail}) — Cause: ${info.cause} Fix: ${info.fix}`;
}
