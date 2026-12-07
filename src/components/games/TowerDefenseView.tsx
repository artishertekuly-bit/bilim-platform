// «Тауер дефенс» (D100): дайындықта тестке жауап беріп тиын жинайсыз, ұяларға мұнара қоясыз, «{t('games.td.start')}»
// басылса сервер толқынды бір рет модельдейді де уақыт сызығын қайтарады. Бұл бет оны ~6 с ішінде SVG-мен ойнатады:
// толқын кезінде серверден хабар келмейді (Render-ге WebSocket ағыны жоқ).
import { useEffect, useMemo, useRef, useState } from 'react';

import { answerAction, Countdown, QuestionPanel, type QuestionView } from '@/components/games/GameUi';
import type { GameViewProps } from '@/components/games/types';
import { useT } from '@/i18n';
import { SEAT_COLORS, type TowerType } from '@/lib/games-api';
import { frameAt, pointAt, type WaveTimeline } from '@/lib/games-ui';
import { cn } from '@/lib/utils';

interface TowerSpec { name: string; cost: number; upgrade: number[]; range: number; every: number; dmg: number[] }
interface Layout {
  path: number[][];
  slots: number[][];
  grid: [number, number];
  towers: Record<TowerType, TowerSpec>;
  base_hp: number;
  quiz_per_wave: number;
  coin_correct: number;
  coin_streak: number;
  leak_dmg: [number, number];
}
interface Defender { seat: number; name: string; left: boolean; wave: number; hp: number; score: number; status: 'prep' | 'won' | 'lost' }
interface TdPublic { waves: number; phase: 'playing' | 'finished'; layout: Layout; players: Defender[] }
interface TdPrivate {
  hp?: number;
  coins?: number;
  wave?: number;
  streak?: number;
  score?: number;
  status?: Defender['status'];
  answered?: number;
  towers?: Record<string, { type: TowerType; level: number }>;
  prep_deadline?: string | null;
  challenge?: QuestionView | null;
  feedback?: { ok: boolean; coins: number } | null;
  last_wave?: WaveTimeline | null;
}

const TOWER_ORDER: TowerType[] = ['arrow', 'frost', 'cannon'];
const MAX_LEVEL = 3;
const PLAY_MS = 6000;

function TowerGlyph({ type, x, y, level }: { type: TowerType; x: number; y: number; level: number }) {
  return (
    <g>
      {type === 'arrow' ? <path d={`M${x} ${y - 0.32} L${x + 0.3} ${y + 0.24} L${x - 0.3} ${y + 0.24} Z`} fill="#111111" /> : null}
      {type === 'frost' ? <circle cx={x} cy={y} r={0.26} fill="#FFFFFF" stroke="#111111" strokeWidth={0.09} strokeDasharray="0.12 0.08" /> : null}
      {type === 'cannon' ? <rect x={x - 0.27} y={y - 0.27} width={0.54} height={0.54} rx={0.08} fill="#111111" /> : null}
      {Array.from({ length: level }, (_, i) => (
        <circle key={i} cx={x - 0.16 + i * 0.16} cy={y + 0.45} r={0.05} fill="#111111" />
      ))}
    </g>
  );
}

export default function TowerDefenseView({ view, act, busy }: GameViewProps) {
  const { t } = useT();
  const pub = view.public as unknown as TdPublic;
  const priv = view.private as TdPrivate;
  const { layout } = pub;
  const mySeat = view.me.seat;
  const isPlayer = mySeat !== null && !view.me.left && priv.hp !== undefined;
  const towers = priv.towers ?? {};
  const coins = priv.coins ?? 0;
  const [selected, setSelected] = useState<number | null>(null);

  // Анимация тек осы бетте жаңа толқын келгенде ойнайды (қайта жүктелгенде ескісі қайталанбайды).
  const timeline = priv.last_wave ?? null;
  const seenWave = useRef<number | null>(timeline?.wave ?? null);
  const [tick, setTick] = useState<number | null>(null);
  useEffect(() => {
    if (!timeline || timeline.wave === seenWave.current) return;
    seenWave.current = timeline.wave;
    const step = Math.min(160, Math.max(60, PLAY_MS / Math.max(1, timeline.ticks)));
    let t = -1;
    const timer = window.setInterval(() => {
      t += 1;
      if (t >= timeline.ticks) {
        window.clearInterval(timer);
        setTick(null);
      } else setTick(t);
    }, step);
    return () => window.clearInterval(timer);
  }, [timeline]);
  const playing = tick !== null && timeline !== null;
  const frame = useMemo(() => (playing && timeline ? frameAt(timeline, tick, layout.leak_dmg) : null), [playing, timeline, tick, layout.leak_dmg]);

  const hp = frame ? frame.hp : (priv.hp ?? layout.base_hp);
  const [gw, gh] = layout.grid;
  const base = layout.path[layout.path.length - 1];
  const start = layout.path[0];
  const slotTower = selected !== null ? towers[String(selected)] : undefined;
  const canBuild = isPlayer && priv.status === 'prep' && !playing && pub.phase === 'playing';
  const ordered = [...pub.players].sort((a, b) => b.wave - a.wave || b.hp - a.hp || b.score - a.score);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-baseline justify-between gap-2 text-[13px] text-bl-ink3">
        <span className="font-semibold text-bl-ink">
          {isPlayer ? t('games.td.waveOf', { n: Math.min((priv.wave ?? 0) + (priv.status === 'prep' ? 1 : 0), pub.waves), total: pub.waves }) : t('games.title.tower_defense')}
        </span>
        <span className="flex items-center gap-2">
          {isPlayer ? <span className="tabular-nums font-semibold text-bl-ink" aria-label={t('games.td.coinsAria', { n: coins })}>● {t('games.td.coins', { n: coins })}</span> : null}
          {canBuild ? <Countdown deadline={priv.prep_deadline} label={t('games.td.prep')} /> : null}
        </span>
      </div>

      {isPlayer ? (
        <section aria-label={t('games.td.field')} className="flex flex-col gap-2.5 rounded-2xl border border-bl-line bg-white p-3">
          <div className="flex items-center gap-2 text-[13px]">
            <span className="font-semibold">{t('games.td.base')}</span>
            <span className="h-2 flex-1 overflow-hidden rounded-full bg-[#ECE9E3]" role="meter" aria-label={t('games.td.baseAria', { hp, max: layout.base_hp })} aria-valuenow={hp} aria-valuemin={0} aria-valuemax={layout.base_hp}>
              <i className="block h-full rounded-full bg-bl-ink transition-[width]" style={{ width: `${(100 * hp) / layout.base_hp}%` }} />
            </span>
            <span className="w-16 text-right tabular-nums">{hp} HP</span>
          </div>
          <svg aria-hidden="true" viewBox={`-0.5 -0.5 ${gw} ${gh}`} className="w-full touch-manipulation select-none" style={{ aspectRatio: `${gw} / ${gh}` }}>
            <polyline points={layout.path.map(([x, y]) => `${x},${y}`).join(' ')} fill="none" stroke="#ECE9E3" strokeWidth={0.72} strokeLinejoin="round" strokeLinecap="round" />
            <polyline points={layout.path.map(([x, y]) => `${x},${y}`).join(' ')} fill="none" stroke="#D6D2CA" strokeWidth={0.04} strokeDasharray="0.15 0.15" />
            <circle cx={start[0]} cy={start[1]} r={0.18} fill="#FFFFFF" stroke="#4A4A4A" strokeWidth={0.06} />
            <rect x={base[0] - 0.32} y={base[1] - 0.32} width={0.64} height={0.64} rx={0.1} fill="#111111" />
            {selected !== null && slotTower ? (
              <circle cx={layout.slots[selected][0]} cy={layout.slots[selected][1]} r={layout.towers[slotTower.type].range} fill="#111111" fillOpacity={0.04} stroke="#111111" strokeOpacity={0.25} strokeWidth={0.03} />
            ) : null}
            {layout.slots.map(([x, y], i) => {
              const tower = towers[String(i)];
              return (
                <g key={i} onClick={() => canBuild && setSelected(i)} className={canBuild ? 'cursor-pointer' : undefined}>
                  <circle cx={x} cy={y} r={0.42} fill="#FFFFFF" stroke={selected === i ? '#111111' : '#C9C4BA'} strokeWidth={selected === i ? 0.08 : 0.04} strokeDasharray={tower ? undefined : '0.1 0.08'} />
                  {tower ? <TowerGlyph type={tower.type} x={x} y={y} level={tower.level} /> : null}
                </g>
              );
            })}
            {frame?.shots.map(([t, slot, ids], i) =>
              ids.map((id) => {
                const enemy = frame.enemies.find((e) => e.id === id);
                if (!enemy) return null;
                const [ex, ey] = pointAt(layout.path, enemy.pos);
                const [sx, sy] = layout.slots[slot];
                return <line key={`${t}-${i}-${id}`} x1={sx} y1={sy} x2={ex} y2={ey} stroke="#111111" strokeOpacity={0.45} strokeWidth={0.05} />;
              }),
            )}
            {frame?.enemies.map((e) => {
              const [x, y] = pointAt(layout.path, e.pos);
              const r = e.boss ? 0.32 : 0.2;
              return (
                <g key={e.id}>
                  <circle cx={x} cy={y} r={r} fill={e.boss ? '#111111' : '#6B6B6B'} />
                  <rect x={x - 0.25} y={y - r - 0.16} width={0.5} height={0.07} fill="#ECE9E3" />
                  <rect x={x - 0.25} y={y - r - 0.16} width={0.5 * e.share} height={0.07} fill="#111111" />
                </g>
              );
            })}
          </svg>
          {playing ? (
            <button type="button" onClick={() => setTick(null)} className="h-9 self-end rounded-[10px] border border-bl-line bg-white px-3 text-[13px] font-semibold">
              {t('games.td.skip')}
            </button>
          ) : null}
          <div className="grid grid-cols-6 gap-1.5" role="group" aria-label={t('games.td.slots')}>
            {layout.slots.map((_, i) => {
              const tower = towers[String(i)];
              return (
                <button
                  key={i}
                  type="button"
                  disabled={!canBuild}
                  aria-pressed={selected === i}
                  aria-label={t('games.td.slotAria', { n: i + 1, what: tower ? t('games.td.towerLevel', { name: layout.towers[tower.type].name, level: tower.level }) : t('games.empty') })}
                  onClick={() => setSelected(selected === i ? null : i)}
                  className={cn('h-9 rounded-[10px] border text-[12px] font-semibold tabular-nums disabled:opacity-50', selected === i ? 'border-bl-ink bg-bl-ink text-white' : 'border-bl-line bg-white')}
                >
                  {i + 1}
                </button>
              );
            })}
          </div>
          {canBuild && selected !== null ? (
            <div className="flex flex-col gap-2 rounded-xl bg-bl-bg p-2.5">
              {slotTower ? (
                <div className="flex items-center justify-between gap-2 text-sm">
                  <span>
                    <b>{layout.towers[slotTower.type].name}</b> · {t('games.td.levelDmg', { level: slotTower.level, dmg: layout.towers[slotTower.type].dmg[slotTower.level - 1] })}
                  </span>
                  {slotTower.level < MAX_LEVEL ? (
                    <button
                      type="button"
                      disabled={busy || coins < layout.towers[slotTower.type].upgrade[slotTower.level - 1]}
                      onClick={() => void act({ type: 'upgrade', cell: selected })}
                      className="h-9 rounded-[10px] bg-bl-btn px-3 text-[13px] font-semibold text-white disabled:opacity-50"
                    >
                      {t('games.td.upgrade', { n: layout.towers[slotTower.type].upgrade[slotTower.level - 1] })}
                    </button>
                  ) : (
                    <span className="text-[13px] text-bl-ink2">{t('games.td.max')}</span>
                  )}
                </div>
              ) : (
                <div className="grid grid-cols-3 gap-1.5">
                  {TOWER_ORDER.map((type) => (
                    <button
                      key={type}
                      type="button"
                      disabled={busy || coins < layout.towers[type].cost}
                      onClick={() => void act({ type: 'place', cell: selected, option: type })}
                      className="flex flex-col items-center gap-0.5 rounded-[10px] border border-bl-line bg-white px-1 py-2 text-[13px] font-semibold disabled:opacity-50"
                    >
                      <span>{layout.towers[type].name}</span>
                      <span className="text-[12px] font-normal text-bl-ink2">{t('games.td.coins', { n: layout.towers[type].cost })}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          ) : null}
          <p className="m-0 text-[12px] leading-[1.4] text-bl-ink2">
            {t('games.td.legend')}
          </p>
        </section>
      ) : null}

      {isPlayer && timeline && !playing ? (
        <p role="status" className={cn('m-0 rounded-[14px] px-3.5 py-3 text-[15px] font-semibold', timeline.leaks ? 'bg-bl-badbg text-bl-badtext' : 'bg-bl-okbg text-[#14532D]')}>
          {t('games.td.waveSummary', { wave: timeline.wave, kills: timeline.kills, leaks: timeline.leaks, dmg: timeline.hp_before - timeline.hp_after })}
        </p>
      ) : null}

      {isPlayer && priv.feedback && priv.status === 'prep' && !playing ? (
        <p role="status" className={cn('m-0 rounded-[14px] px-3.5 py-3 text-[15px] font-semibold', priv.feedback.ok ? 'bg-bl-okbg text-[#14532D]' : 'bg-bl-badbg text-bl-badtext')}>
          {priv.feedback.ok
            ? t('games.td.correct', { n: priv.feedback.coins })
            : priv.feedback.coins < 0
              ? t('games.td.wrongLoss', { n: -priv.feedback.coins })
              : t('games.td.wrong')}
        </p>
      ) : null}

      {canBuild && priv.challenge ? (
        <QuestionPanel
          key={priv.challenge.qid}
          question={priv.challenge}
          canAnswer
          busy={busy}
          tag={t('games.td.tag', { n: (priv.answered ?? 0) + 1, total: layout.quiz_per_wave, coins: layout.coin_correct })}
          onAnswer={(answer) => void act(answerAction(answer))}
        />
      ) : null}

      {canBuild ? (
        <button
          type="button"
          disabled={busy}
          onClick={() => void act({ type: 'launch' })}
          className="h-[52px] rounded-[14px] border-0 bg-bl-btn text-[15px] font-semibold text-white disabled:opacity-50"
        >
          {t('games.td.start')}
        </button>
      ) : null}

      {isPlayer && !playing && priv.status === 'won' ? (
        <p role="status" className="m-0 rounded-[14px] bg-bl-okbg px-3.5 py-3 text-[15px] font-semibold text-[#14532D]">{t('games.td.won', { n: priv.score })}</p>
      ) : null}
      {isPlayer && !playing && priv.status === 'lost' ? (
        <p role="status" className="m-0 rounded-[14px] bg-bl-badbg px-3.5 py-3 text-[15px] font-semibold text-bl-badtext">{t('games.td.lost', { n: Math.max(0, (priv.wave ?? 1) - 1) })}</p>
      ) : null}

      <section aria-label={t('games.td.defenders')} className="flex flex-col gap-1.5 rounded-2xl border border-bl-line bg-white p-3">
        {ordered.map((p) => (
          <div key={p.seat} className={cn('flex items-center justify-between gap-2 text-[14px]', p.left && 'opacity-50')}>
            <span className="flex min-w-0 items-center gap-1.5 font-semibold">
              <i aria-hidden="true" className="h-2.5 w-2.5 flex-none rounded-[3px]" style={{ background: SEAT_COLORS[p.seat % SEAT_COLORS.length] }} />
              <span className="truncate">{p.seat === mySeat ? t('games.you') : p.name}</span>
            </span>
            <span className="whitespace-nowrap tabular-nums text-bl-ink3">
              {p.status === 'lost' ? t('games.td.st.lost') : p.status === 'won' ? t('games.td.st.won') : t('games.td.st.wave', { n: p.wave, total: pub.waves })} · {p.hp} HP · {t('games.points', { n: p.score })}
            </span>
          </div>
        ))}
      </section>
    </div>
  );
}
