// Tutor API клиенті: /api/tutor/v1 (architect/v2/api-kelisimderi.md §4).
// Типтер backend/app/tutor/dto.py-дағы Pydantic модельдерімен бірдей. Клиентке тек мәтін келеді:
// тегтер, күй, сценарий және M мәндері серверде қалады (api §4.2).

import { useMemo } from 'react';

import { getAiApiBaseUrl } from '@/lib/ai-api';
import { intlLocale, tr } from '@/i18n';
import { getLocale, langHeaders } from '@/lib/locale';
import { useAuth } from '@/lib/auth-context';

export const MAX_TUTOR_MESSAGE_CHARS = 2000;

export type BlockedReason = 'cooldown' | 'teacher';

export interface TutorSubject { id: string; title: string; grade: number }
// D105: a textbook image picked by the tutor. The model only ever sees a text tag, never the pixels.
export type TutorVisualType = 'map' | 'table' | 'diagram' | 'chart' | 'portrait' | 'artifact' | 'scene' | 'photo';
export interface TutorVisual {
  id: string;
  url: string;
  title: string;
  asset_type: TutorVisualType | string;
  book: string | null;
  page: number | null;
  width?: number | null;
  height?: number | null;
}
export interface TutorMessage {
  message_id: string;
  role: 'student' | 'tutor';
  text: string;
  created_at: string;
  visuals?: TutorVisual[];
}
export interface Conversation {
  conversation_id: string;
  // One conversation across all subjects (D93); the subject only labels the stored row.
  subject: TutorSubject | null;
  messages: TutorMessage[];
  blocked_until: string | null;
  blocked_reason: BlockedReason | null;
  /** D107: емтиханда не ойында жақында қате кеткен тақырыптар — тьютор оларды өзі қайталауға ұсынады. */
  review_topics?: ReviewTopic[];
}
export interface ReviewTopic { topic_id: string; title: string }
export interface MessagesPage { messages: TutorMessage[]; has_more: boolean }
export interface BlockState { student_id: string; blocked_until: string | null; blocked_reason: BlockedReason | null }
export interface StreamDone { message_id: string; suggestions: string[]; visuals?: TutorVisual[] }

// Relative URLs (`/static/visuals/...`) are served by the AI backend; absolute ones (CDN / Nginx) pass through.
export function visualSrc(url: string): string {
  return url.startsWith('/') ? `${getAiApiBaseUrl()}${url}` : url;
}
export interface StreamBlocked { blocked_until: string | null; blocked_reason: BlockedReason; message: string }

export class TutorApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
    readonly details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = 'TutorApiError';
  }
}

const PREFIX = '/api/tutor/v1';

type ErrorBody = { error?: { code?: string; message?: string; details?: Record<string, unknown> }; detail?: unknown };

function parseError(status: number, raw: string): TutorApiError {
  let body: ErrorBody | null = null;
  try {
    body = raw ? (JSON.parse(raw) as ErrorBody) : null;
  } catch {
    body = null;
  }
  const detail = typeof body?.detail === 'string' ? body.detail : undefined;
  return new TutorApiError(
    body?.error?.message ?? detail ?? tr('common.requestFailed'),
    status,
    body?.error?.code ?? 'HTTP_ERROR',
    body?.error?.details ?? {},
  );
}

async function request<T>(token: string | undefined, path: string, init: RequestInit = {}): Promise<T> {
  if (!token) throw new TutorApiError(tr('tutor.signIn'), 401, 'UNAUTHENTICATED');
  let response: Response;
  try {
    response = await fetch(`${getAiApiBaseUrl()}${PREFIX}${path}`, {
      ...init,
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        Authorization: `Bearer ${token}`,
        ...langHeaders(),
        ...(init.headers ?? {}),
      },
    });
  } catch {
    throw new TutorApiError(tr('common.network'), 0, 'NETWORK');
  }
  const text = await response.text();
  if (!response.ok) throw parseError(response.status, text);
  return (text ? JSON.parse(text) : null) as T;
}

export function newRequestId(): string {
  return crypto.randomUUID();
}

export interface StreamCallbacks {
  onToken: (chunk: string) => void;
  onDone: (payload: StreamDone) => void;
  onBlocked: (payload: StreamBlocked) => void;
  onError: (error: TutorApiError) => void;
}

// POST ағыны: EventSource емес, fetch оқылады (api §2.5). Үзілсе, сол clientRequestId-мен қайта жіберуге болады.
async function streamMessage(
  token: string | undefined,
  conversationId: string,
  text: string,
  callbacks: StreamCallbacks,
  clientRequestId: string,
  signal?: AbortSignal,
): Promise<void> {
  if (!token) throw new TutorApiError(tr('tutor.signIn'), 401, 'UNAUTHENTICATED');
  let response: Response;
  try {
    response = await fetch(`${getAiApiBaseUrl()}${PREFIX}/conversations/${conversationId}/messages`, {
      method: 'POST',
      signal,
      headers: {
        Accept: 'text/event-stream',
        'Content-Type': 'application/json',
        Authorization: `Bearer ${token}`,
        ...langHeaders(),
      },
      body: JSON.stringify({ client_request_id: clientRequestId, text }),
    });
  } catch (err) {
    if ((err as Error).name === 'AbortError') return;
    throw new TutorApiError(tr('common.network'), 0, 'NETWORK');
  }
  if (!response.ok || !response.body) throw parseError(response.status, await response.text());

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let eventName = 'message';
  let dataLines: string[] = [];

  const flush = () => {
    if (!dataLines.length) return;
    const raw = dataLines.join('\n');
    const name = eventName;
    dataLines = [];
    eventName = 'message';
    let payload: Record<string, unknown>;
    try {
      payload = JSON.parse(raw) as Record<string, unknown>;
    } catch {
      return;
    }
    if (name === 'token' && typeof payload.text === 'string') callbacks.onToken(payload.text);
    else if (name === 'done') callbacks.onDone(payload as unknown as StreamDone);
    else if (name === 'blocked') callbacks.onBlocked(payload as unknown as StreamBlocked);
    else if (name === 'error') {
      callbacks.onError(
        new TutorApiError(
          typeof payload.message === 'string' ? payload.message : tr('tutor.replyError'),
          503,
          typeof payload.code === 'string' ? payload.code : 'STREAM_ERROR',
        ),
      );
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split(/\r?\n/);
    buffer = lines.pop() ?? '';
    for (const line of lines) {
      if (line === '') flush();
      else if (line.startsWith('event:')) eventName = line.slice(6).trim();
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
    }
  }
  flush();
}

export function createTutorApi(token: string | undefined) {
  return {
    subjects: () => request<TutorSubject[]>(token, '/subjects'),
    // Without a subject: the student's single conversation; the tutor searches every subject (D93).
    currentConversation: () => request<Conversation>(token, '/conversations/current'),
    messages: (conversationId: string, before?: string, limit = 30) =>
      request<MessagesPage>(
        token,
        `/conversations/${conversationId}/messages?limit=${limit}${before ? `&before=${encodeURIComponent(before)}` : ''}`,
      ),
    send: (
      conversationId: string,
      text: string,
      callbacks: StreamCallbacks,
      clientRequestId = newRequestId(),
      signal?: AbortSignal,
    ) => streamMessage(token, conversationId, text, callbacks, clientRequestId, signal),
    teacherBlockState: (studentId: string) => request<BlockState>(token, `/teacher/students/${studentId}/block`),
    teacherUnblock: (studentId: string, clientRequestId = newRequestId()) =>
      request<BlockState>(token, `/teacher/students/${studentId}/unblock`, {
        method: 'POST',
        body: JSON.stringify({ client_request_id: clientRequestId }),
      }),
    teacherLock: (studentId: string, clientRequestId = newRequestId()) =>
      request<BlockState>(token, `/teacher/students/${studentId}/lock`, {
        method: 'POST',
        body: JSON.stringify({ client_request_id: clientRequestId }),
      }),
  };
}

export type TutorApi = ReturnType<typeof createTutorApi>;

export function useTutorApi(): TutorApi {
  const { session } = useAuth();
  const token = session?.access_token;
  return useMemo(() => createTutorApi(token), [token]);
}

export const tutorKeys = {
  subjects: ['tutor', 'subjects'] as const,
  conversation: ['tutor', 'conversation'] as const,
  block: (studentId: string) => ['tutor', 'block', studentId] as const,
};

export function formatBlockedUntil(value: string | null): string {
  if (!value) return '';
  return new Date(value).toLocaleTimeString(intlLocale(getLocale()), { hour: '2-digit', minute: '2-digit' });
}
