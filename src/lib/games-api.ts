// Ойын API клиенті: /api/games/v1 (architect/v2/geimifikatsiya.md §5–§7). Ойын күйін сервер басқарады:
// клиент тек әрекет жібереді, ал күйдің проекциясын әрекет жауабынан және Realtime Broadcast-тың private
// арналарынан алады (D67). Хабар келмей қалса, бет күйді API-дан қайта сұрайды.

import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef } from 'react';

import { localizedRecord, tr, type MessageKey } from '@/i18n';
import { supabase } from '@/integrations/supabase/client';
import { getAiApiBaseUrl } from '@/lib/ai-api';
import { langHeaders } from '@/lib/locale';
import { useAuth } from '@/lib/auth-context';

export type GameType =
  | 'conquest' | 'checkers' | 'battleship' | 'debate' | 'baige' | 'auction' | 'fact_check' | 'escape_room'
  | 'tower_defense' | 'spyfall' | 'bunker';
export type GameMode = 'multi' | 'bot' | 'solo';
/** D104: `preparing` — аралас деңгейлі тапсырмалар фонда құрылып жатыр (бөлме ашық, ойын әлі басталмаған). */
export type RoomStatus = 'preparing' | 'lobby' | 'playing' | 'finished' | 'abandoned';

export interface GameInfo {
  type: GameType;
  title: string;
  players: string;
  summary: string;
  modes: GameMode[];
}

/** D103: атау, ойыншы саны мен сипаттама — getter, оқылған сәтте ағымдағы тілде. */
function gameInfo(type: GameType, modes: GameMode[]): GameInfo {
  return {
    type,
    modes,
    get title() {
      return tr(`games.title.${type}` as MessageKey);
    },
    get players() {
      return tr(`games.players.${type}` as MessageKey);
    },
    get summary() {
      return tr(`games.summary.${type}` as MessageKey);
    },
  };
}

export const GAMES: GameInfo[] = [
  gameInfo('conquest', ['multi']),
  gameInfo('baige', ['multi', 'solo']),
  gameInfo('checkers', ['multi', 'bot']),
  gameInfo('battleship', ['multi', 'bot']),
  gameInfo('debate', ['multi']),
  gameInfo('auction', ['multi', 'solo']),
  gameInfo('fact_check', ['multi', 'solo']),
  gameInfo('escape_room', ['multi', 'solo']),
  gameInfo('tower_defense', ['multi', 'solo']),
  gameInfo('spyfall', ['multi']),
  gameInfo('bunker', ['multi']),
];

/** D100: «Шпион» мен «Бункер» кемінде 3 ойыншымен басталады — лобби мен мұғалім бетіндегі түсініктеме. */
export const MIN_PLAYERS_HINT: Partial<Record<GameType, string>> = localizedRecord({
  spyfall: 'games.minPlayers.spyfall',
  bunker: 'games.minPlayers.bunker',
});

export const GAME_TITLE: Record<GameType, string> = localizedRecord(
  Object.fromEntries(GAMES.map((g) => [g.type, `games.title.${g.type}` as MessageKey])) as Record<GameType, MessageKey>,
);

/** D102: уақытша жабық ойындар — жаңа бөлме ашылмайды (бұрын ашылғаны аяқталады). Дебат тезистері қайта құрылуда. */
export const HIDDEN_GAMES: ReadonlySet<GameType> = new Set<GameType>(['debate']);
export const OPEN_GAMES: GameInfo[] = GAMES.filter((g) => !HIDDEN_GAMES.has(g.type));

export interface RoomPlayer { seat: number; name: string; left: boolean; user_id: string }
export interface RoomSummary {
  room_id: string;
  game_type: GameType;
  mode: GameMode;
  status: RoomStatus;
  join_code: string | null;
  host_role: 'student' | 'teacher';
  is_host?: boolean;
  scope: { subject_id: string | null; book: string | null; labels: string[] };
  settings: Record<string, number>;
  min_players: number;
  max_players: number;
  players: RoomPlayer[];
  created_at: string | null;
  started_at: string | null;
  /** D104: фондық дайындау сәтсіз болса (abandoned) — себебі. */
  error?: { code: string; message: string };
}

// Ойынның проекциясы ойынға қарай әртүрлі: бетте әр ойынның өз типі қолданылады.
export type PublicView = Record<string, unknown> & { game: GameType; phase: string; deadline: string | null };
export type PrivateView = Record<string, unknown>;

export interface RoomView {
  room: RoomSummary;
  version: number;
  public: PublicView | null;
  private: PrivateView;
  me: { user_id: string; seat: number | null; left: boolean };
}

export interface MyRoom {
  room_id: string;
  game_type: GameType;
  mode: GameMode;
  status: RoomStatus;
  join_code: string | null;
  is_host: boolean;
  players: number;
  created_at: string;
}

export interface PracticeRecord { best_score: number | null; best_correct: number | null; achieved_at: string | null }

/**
 * D102: «Пәндер» — ойын мен емтиханның біріңғай сұрақ көзі. Банкте тесті бар не оқулығы бар пән.
 * `can_generate` — банкте жетпесе, тапшылықты ЖИ оқулық мәтінінен құра ала ма (оқулығы барда ғана).
 */
export interface Subject { subject_id: string; title: string; mcq: number; can_generate: boolean }

/** Пән таңдалады, тақырып міндетті емес: бос болса — бүкіл пән. */
export interface SubjectFields {
  subject_id: string;
  topic_query?: string | null;
}

export interface CreateRoomBody extends SubjectFields {
  game_type: GameType;
  mode: GameMode;
  settings: Record<string, number>;
}

/** Бөлме ашпай: банкте қанша сұрақ бар (тек метадерек), ойынға қанша керек, ЖИ генерациясы керек пе. */
export interface SourcePreview {
  source: 'subject';
  available: number;
  needed: number;
  deficit: number;
  generate: boolean;
  ready: boolean;
  can_generate: boolean;
  /** D100: карта ойындарында (Шпион, Бункер) саналатыны — сұрақ емес, элемент. */
  unit?: 'cards';
}

/** Алдын ала қарау осыдан көп санамайды (емтихан іздеуінің бір жинағы). */
export const PREVIEW_CAP = 50;

export type TowerType = 'arrow' | 'frost' | 'cannon';

/** D104: емтихан форматындағы жауап (сәйкестендіру, реттілік, қате қадам, дұрыс/бұрыс, басымдық, формула, слайдер). */
export interface TaskAnswer {
  option_id?: string;
  pairs?: { left_id: string; right_id: string }[];
  order?: string[];
  step_id?: string;
  verdict?: boolean;
  ranking?: string[];
  placement?: Record<string, string>;
  value?: number;
}

export type GameAction =
  | { type: 'pick'; cell: number }
  | { type: 'card'; card: 'fifty' | 'double' | 'second' | 'shield'; cell?: number }
  | { type: 'answer'; option: string }
  | { type: 'answer'; answer: TaskAnswer }
  | { type: 'move'; path: number[] }
  | { type: 'place'; ships: number[][] }
  | { type: 'auto_place' }
  | { type: 'shoot'; cell: number }
  | { type: 'submit'; text: string }
  | { type: 'decide'; choice: 'stop' | 'continue' }
  | { type: 'bet'; amount: number }
  | { type: 'verdict'; choice: 'true' } | { type: 'verdict'; choice: 'false'; option?: string }
  | { type: 'next' }
  | { type: 'code'; code: string }
  | { type: 'place'; cell: number; option: TowerType }
  | { type: 'upgrade'; cell: number }
  | { type: 'launch' }
  | { type: 'guess'; option: string }
  | { type: 'call_vote' }
  | { type: 'vote'; seat: number };

export class GamesApiError extends Error {
  constructor(message: string, readonly status: number, readonly code: string) {
    super(message);
    this.name = 'GamesApiError';
  }
}

const PREFIX = '/api/games/v1';

async function request<T>(token: string | undefined, path: string, init: RequestInit = {}): Promise<T> {
  if (!token) throw new GamesApiError(tr('games.err.signIn'), 401, 'UNAUTHENTICATED');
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
    throw new GamesApiError(tr('common.network'), 0, 'NETWORK');
  }
  const text = await response.text();
  if (!response.ok) {
    let body: { error?: { code?: string; message?: string }; detail?: unknown } | null = null;
    try {
      body = text ? JSON.parse(text) : null;
    } catch {
      body = null;
    }
    throw new GamesApiError(
      body?.error?.message ?? (typeof body?.detail === 'string' ? body.detail : tr('common.requestFailed')),
      response.status,
      body?.error?.code ?? 'HTTP_ERROR',
    );
  }
  return (text ? JSON.parse(text) : null) as T;
}

export function createGamesApi(token: string | undefined) {
  return {
    subjects: () => request<Subject[]>(token, '/subjects'),
    preview: (body: SubjectFields & { game_type: GameType }) =>
      request<SourcePreview>(token, '/sources/preview', { method: 'POST', body: JSON.stringify(body) }),
    myRooms: () => request<MyRoom[]>(token, '/rooms/mine'),
    record: () => request<PracticeRecord>(token, '/practice/record'),
    createRoom: (body: CreateRoomBody) => request<RoomView>(token, '/rooms', { method: 'POST', body: JSON.stringify(body) }),
    join: (code: string) => request<RoomView>(token, '/rooms/join', { method: 'POST', body: JSON.stringify({ code }) }),
    room: (roomId: string) => request<RoomView>(token, `/rooms/${roomId}`),
    start: (roomId: string) => request<RoomView>(token, `/rooms/${roomId}/start`, { method: 'POST' }),
    leave: (roomId: string) => request<{ left: boolean }>(token, `/rooms/${roomId}/leave`, { method: 'POST' }),
    act: (roomId: string, action: GameAction) =>
      request<RoomView>(token, `/rooms/${roomId}/actions`, {
        method: 'POST',
        body: JSON.stringify({ client_request_id: crypto.randomUUID(), ...action }),
      }),
  };
}

export type GamesApi = ReturnType<typeof createGamesApi>;

export function useGamesApi(): GamesApi {
  const { session } = useAuth();
  const token = session?.access_token;
  return useMemo(() => createGamesApi(token), [token]);
}

export const gamesKeys = {
  subjects: ['games', 'subjects'] as const,
  mine: ['games', 'mine'] as const,
  record: ['games', 'record'] as const,
  room: (roomId: string) => ['games', 'room', roomId] as const,
};

type BroadcastState = { room_id: string; version: number; status: RoomStatus; room: RoomSummary; public: PublicView | null };
/** D104: тілі бөлменікінен басқа ойыншыға жеке арнамен оның тіліндегі ортақ көрініс те келеді (`public`). */
type BroadcastPrivate = { room_id: string; version: number; private: PrivateView; public?: PublicView | null };

/** Ортақ арнаның көрінісі ойыншының тіліндегі нұсқасын (сол не жаңа нұсқа) қайта жазбайды. */
export function mergeShared(current: RoomView & { localized?: number }, message: BroadcastState): RoomView | null {
  if (message.version < current.version) return null;
  const keepLocalized = current.localized !== undefined && current.localized >= message.version;
  return {
    ...current,
    version: message.version,
    room: { ...message.room, is_host: current.room.is_host },
    public: keepLocalized ? current.public : message.public ?? (message.status === 'lobby' ? null : current.public),
  };
}

export function mergeOwn(current: RoomView & { localized?: number }, message: BroadcastPrivate): RoomView | null {
  if (message.version < current.version) return null;
  if (message.public === undefined) return { ...current, private: message.private };
  return { ...current, version: message.version, private: message.private, public: message.public, localized: message.version } as RoomView;
}

const POLL_MS = 3000;
const SILENCE_MS = 6000;

// Бөлменің күйі: HTTP (бірінші жүктеу, қайта қосылу) + Realtime (D67). Хабар реті `version` бойынша тексеріледі.
export function useLiveRoom(roomId: string | undefined) {
  const api = useGamesApi();
  const { session } = useAuth();
  const queryClient = useQueryClient();
  const lastMessage = useRef(0);
  const key = gamesKeys.room(roomId ?? '');

  const query = useQuery({
    queryKey: key,
    queryFn: () => api.room(roomId as string),
    enabled: Boolean(roomId && session?.access_token),
    staleTime: 0,
    refetchInterval: (q) => {
      const status = q.state.data?.room.status;
      if (status !== 'preparing' && status !== 'lobby' && status !== 'playing') return false;
      return Date.now() - lastMessage.current > SILENCE_MS ? POLL_MS : false;
    },
  });

  const userId = query.data?.me.user_id;
  const token = session?.access_token;

  useEffect(() => {
    if (!roomId || !token || !userId) return undefined;
    void supabase.realtime.setAuth(token);
    const merge = (patch: (current: RoomView) => RoomView | null) => {
      lastMessage.current = Date.now();
      queryClient.setQueryData<RoomView>(key, (current) => (current ? patch(current) ?? current : current));
    };
    const shared = supabase
      .channel(`room:${roomId}`, { config: { private: true } })
      .on('broadcast', { event: 'state' }, ({ payload }) => {
        const message = payload as BroadcastState;
        merge((current) => mergeShared(current, message));
      })
      .subscribe((status) => {
        if (status === 'SUBSCRIBED') void queryClient.invalidateQueries({ queryKey: key });
      });
    const own = supabase
      .channel(`room:${roomId}:player:${userId}`, { config: { private: true } })
      .on('broadcast', { event: 'private' }, ({ payload }) => {
        const message = payload as BroadcastPrivate;
        merge((current) => mergeOwn(current, message));
      })
      .subscribe();
    const onVisible = () => {
      if (document.visibilityState === 'visible') void queryClient.invalidateQueries({ queryKey: key });
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      document.removeEventListener('visibilitychange', onVisible);
      void supabase.removeChannel(shared);
      void supabase.removeChannel(own);
    };
    // key тұрақты: roomId-ден құралады.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [roomId, token, userId, queryClient]);

  const setView = (view: RoomView) => {
    queryClient.setQueryData<RoomView>(key, (current) => (current && current.version > view.version ? current : view));
  };

  return { ...query, setView };
}

// Сервер уақытына қарай кері санау: deadline өткен соң сервердің фондық циклі күйді өзі ауыстырады.
export function secondsLeft(deadline: string | null | undefined, now: number): number | null {
  if (!deadline) return null;
  return Math.max(0, Math.ceil((new Date(deadline).getTime() - now) / 1000));
}

// Ойыншы түстері (дизайн: AdisBoard.dc.html PLAYERS).
export const SEAT_COLORS = ['#2563EB', '#C2410C', '#15803D', '#BE185D', '#7C3AED', '#0891B2'];
