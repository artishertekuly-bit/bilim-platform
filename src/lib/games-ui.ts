// Ойын беттеріне ортақ мәтіндер.
import { localizedRecord, tr } from '@/i18n';
import type { GameType } from '@/lib/games-api';

export const FINISH_REASON: Record<string, string> = localizedRecord({
  opponent_left: 'games.finish.opponent_left',
  draw: 'games.finish.draw',
  no_moves: 'games.finish.no_moves',
  time_limit: 'games.finish.time_limit',
  board_full: 'games.finish.board_full',
  players_left: 'games.finish.players_left',
});

export const FINISH_TITLE: Record<GameType, string> = localizedRecord({
  conquest: 'games.over.conquest',
  checkers: 'games.over.checkers',
  battleship: 'games.over.battleship',
  debate: 'games.over.debate',
  baige: 'games.over.baige',
  auction: 'games.over.auction',
  fact_check: 'games.over.fact_check',
  escape_room: 'games.over.escape_room',
  tower_defense: 'games.over.tower_defense',
  spyfall: 'games.over.spyfall',
  bunker: 'games.over.bunker',
});

/** D104: фондық дайындау неге сәтсіз болды — белгілі код аударылады, қалғаны сервердің хабарымен. */
export function prepareErrorText(error: { code: string; message: string }): string {
  switch (error.code) {
    case 'PREPARE_FAILED':
      return tr('games.prep.failed');
    case 'PREPARE_STALE':
      return tr('games.prep.stale');
    case 'GENERATION_LIMIT':
      return tr('games.prep.limit');
    default:
      return error.message;
  }
}

/** Нәтиже подиумындағы өлшем: эскейп румда ұпай емес, ашылған құлып саналады (D103: тілге қарай «{n} ұпай» / «{n} құлып»). */
export type ScoreUnit = 'points' | 'locks';
export const SCORE_UNIT: Partial<Record<GameType, ScoreUnit>> = { escape_room: 'locks' };

export function scoreUnit(game: GameType | undefined): ScoreUnit {
  return (game && SCORE_UNIT[game]) || 'points';
}

/** «5 ұпай», «3 құлып»: ru/en-де санға қарай көпше түр. */
export function formatScore(n: number, unit: ScoreUnit = 'points'): string {
  return tr(unit === 'locks' ? 'games.locks' : 'games.points', { n });
}

// D99: аукцион ставкасы — 50…баланс, 10-ға еселі; пресеттер баланстың үлесі.
export const BET_STEP = 10;
export const BET_PRESETS: { share: number; label: string }[] = [
  { share: 0.1, label: '10%' },
  { share: 0.25, label: '25%' },
  { share: 0.5, label: '50%' },
  {
    share: 1,
    get label() {
      return tr('games.bet.all');
    },
  },
];

export function clampBet(value: number, min: number, max: number): number {
  if (max < min) return max;
  return Math.min(max, Math.max(min, Math.round(value / BET_STEP) * BET_STEP));
}

// D100: «Тауер дефенс» толқынының уақыт сызығы (серверде бір рет, детерминді модельденеді).
interface EnemyTrack { id: number; hp: number; boss: boolean; spawn: number; track: number[]; end: 'dead' | 'leak'; end_tick: number }
export interface WaveTimeline {
  wave: number;
  ticks: number;
  enemies: EnemyTrack[];
  shots: [number, number, number[], number][];
  kills: number;
  leaks: number;
  score: number;
  hp_before: number;
  hp_after: number;
}

/** Жолдағы нүкте: pos — ұяшық бірлігіндегі қашықтық (бөлшек болса, екі ұяшықтың арасы). */
export function pointAt(path: number[][], pos: number): [number, number] {
  const i = Math.max(0, Math.min(Math.floor(pos), path.length - 1));
  const a = path[i];
  const b = path[Math.min(i + 1, path.length - 1)];
  const f = Math.min(1, Math.max(0, pos - i));
  return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f];
}

/** Толқынның t-тиктегі көрінісі: тірі жаулар (орны, HP үлесі), осы тиктің атулары және базаның HP-ы. */
export function frameAt(timeline: WaveTimeline, tick: number, leakDmg: [number, number]) {
  const damage = new Map<number, number>();
  for (const [t, , ids, dmg] of timeline.shots) {
    if (t > tick) break;
    for (const id of ids) damage.set(id, (damage.get(id) ?? 0) + dmg);
  }
  const enemies = timeline.enemies
    .filter((e) => tick >= e.spawn && tick <= e.end_tick)
    .map((e) => ({
      id: e.id,
      boss: e.boss,
      pos: e.track[Math.min(tick - e.spawn, e.track.length - 1)] / 10,
      share: Math.max(0, 1 - (damage.get(e.id) ?? 0) / e.hp),
    }));
  const leaked = timeline.enemies
    .filter((e) => e.end === 'leak' && e.end_tick < tick)
    .reduce((sum, e) => sum + (e.boss ? leakDmg[1] : leakDmg[0]), 0);
  return { enemies, shots: timeline.shots.filter(([t]) => t === tick), hp: Math.max(0, timeline.hp_before - leaked) };
}

/** Эскейп румның уақыты: 110 → «1:50». */
export function formatTime(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '—';
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}
