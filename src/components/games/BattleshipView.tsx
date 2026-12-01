// Теңіз шайқасы (geimifikatsiya §4.3, D50). Өз кемелерің тек жеке арнадан келеді, қарсыластыкі ешқашан келмейді.
import { useMemo, useState, type CSSProperties } from 'react';

import { Button } from '@/components/bl/ui';
import { useT } from '@/i18n';
import { answerAction, Countdown, LastAnswer, QuestionPanel, StatusBanner, type QuestionView } from '@/components/games/GameUi';
import type { GameViewProps } from '@/components/games/types';

interface Player {
  id: string; seat: number; name: string; bot: boolean; left: boolean; placed: boolean;
  board: Record<string, 'hit' | 'miss'>; sunk: number[][]; ships_left: number;
}
interface BattlePublic {
  size: number;
  fleet: number[];
  players: Player[];
  turn_seat: number | null;
  phase: 'placement' | 'question' | 'shoot' | 'bot' | 'finished';
  deadline: string | null;
  question: QuestionView | null;
  last: { seat?: number; cell?: number; result?: 'hit' | 'miss' | 'sunk'; ok?: boolean; right_option?: string; timeout?: boolean } | null;
}
interface BattlePrivate { my_ships?: number[][] }

const SIZE = 6;

function around(cell: number): number[] {
  const r = Math.floor(cell / SIZE);
  const c = cell % SIZE;
  const out: number[] = [];
  for (let rr = r - 1; rr <= r + 1; rr += 1)
    for (let cc = c - 1; cc <= c + 1; cc += 1) if (rr >= 0 && rr < SIZE && cc >= 0 && cc < SIZE) out.push(rr * SIZE + cc);
  return out;
}

function Grid({ cells, onCell, label }: { cells: (i: number) => { style: CSSProperties; mark: string; enabled: boolean; aria?: string }; onCell?: (i: number) => void; label: string }) {
  return (
    <div className="grid grid-cols-6 gap-1" role="grid" aria-label={label}>
      {Array.from({ length: SIZE * SIZE }, (_, i) => {
        const cell = cells(i);
        return (
          <button key={i} type="button" disabled={!cell.enabled} onClick={() => onCell?.(i)}
            aria-label={`${label}: ${String.fromCharCode(65 + (i % SIZE))}${Math.floor(i / SIZE) + 1}${cell.aria ? `, ${cell.aria}` : ''}`}
            className="flex aspect-square items-center justify-center rounded-lg border-0 p-0 text-xl font-bold disabled:cursor-default"
            style={cell.style}>
            {cell.mark}
          </button>
        );
      })}
    </div>
  );
}
function Placement({ fleet, act, busy }: { fleet: number[]; act: GameViewProps['act']; busy: boolean }) {
  const { t } = useT();
  const [ships, setShips] = useState<number[][]>([]);
  const [vertical, setVertical] = useState(false);
  const remaining = useMemo(() => {
    const left = [...fleet];
    for (const ship of ships) left.splice(left.indexOf(ship.length), 1);
    return left;
  }, [fleet, ships]);
  const occupied = new Set(ships.flat());
  const blocked = new Set(ships.flat().flatMap(around));
  const length = remaining[0];

  const place = (cell: number) => {
    if (!length) return;
    const r = Math.floor(cell / SIZE);
    const c = cell % SIZE;
    const cells = Array.from({ length }, (_, k) => (vertical ? (r + k) * SIZE + c : r * SIZE + c + k));
    const inside = vertical ? r + length <= SIZE : c + length <= SIZE;
    if (!inside || cells.some((x) => blocked.has(x))) return;
    setShips([...ships, cells]);
  };

  return (
    <div className="flex flex-col gap-3">
      <p className="m-0 text-sm text-bl-ink3">
        {length ? t('games.bs.placeN', { n: length }) : t('games.bs.allPlaced')} {t('games.bs.noTouch')}
      </p>
      <Grid label={t('games.bs.myBoard')} onCell={place}
        cells={(i) => ({ enabled: Boolean(length) && !busy, mark: '', aria: occupied.has(i) ? t('games.bs.ship') : undefined,
          style: { background: occupied.has(i) ? '#4A4A4A' : blocked.has(i) ? '#EEF2F7' : '#DDE7F5' } })} />
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" size="sm" full={false} aria-pressed={vertical} onClick={() => setVertical((v) => !v)}>
          {vertical ? t('games.bs.vertical') : t('games.bs.horizontal')}
        </Button>
        <Button variant="secondary" size="sm" full={false} onClick={() => setShips([])}>
          {t('fmt.clear')}
        </Button>
        <Button variant="secondary" size="sm" full={false} disabled={busy} onClick={() => void act({ type: 'auto_place' })}>
          {t('games.bs.auto')}
        </Button>
      </div>
      <Button disabled={remaining.length > 0 || busy} onClick={() => void act({ type: 'place', ships })}>
        {t('auth.confirm')}
      </Button>
    </div>
  );
}

export default function BattleshipView({ view, act, busy }: GameViewProps) {
  const { t } = useT();
  const pub = view.public as unknown as BattlePublic;
  const priv = view.private as BattlePrivate;
  const mySeat = view.me.seat;
  const me = pub.players.find((p) => p.seat === mySeat);
  const enemy = pub.players.find((p) => p.seat !== mySeat) ?? pub.players[1];
  const myTurn = mySeat !== null && pub.turn_seat === mySeat;
  const myShips = new Set((priv.my_ships ?? []).flat());
  const turnPlayer = pub.players.find((p) => p.seat === pub.turn_seat);
  const fleetSize = pub.fleet.length;

  if (pub.phase === 'placement') {
    return (
      <div className="flex flex-col gap-3">
        <StatusBanner title={t('games.bs.placeTitle')} hint={<Countdown deadline={pub.deadline} label={t('games.timeLeft')} />} />
        {me && !me.placed ? (
          <Placement fleet={pub.fleet} act={act} busy={busy} />
        ) : (
          <p className="m-0 rounded-[14px] border border-bl-line bg-white px-3.5 py-3 text-sm">{t('games.bs.readyWait')}</p>
        )}
      </div>
    );
  }

  const aiming = myTurn && pub.phase === 'shoot';
  const finished = pub.phase === 'finished';
  let title = myTurn ? t('games.yourTurn') : t('games.movesNow', { name: turnPlayer?.name ?? t('games.opponent') });
  let hint = myTurn ? t('games.bs.answerToShoot') : t('games.answering');
  if (aiming) {
    title = t('games.bs.fire');
    hint = t('games.bs.pickCell');
  }
  if (pub.phase === 'bot') {
    title = t('games.botThinking');
    hint = '';
  }
  if (finished) {
    title = t('games.over.battleship');
    hint = (enemy?.ships_left ?? 0) === 0 ? t('games.bs.enemySunk') : t('games.bs.mySunk');
  }
  const enemySunk = fleetSize - (enemy?.ships_left ?? fleetSize);

  const enemyCell = (i: number) => {
    const shot = enemy?.board[String(i)];
    const sunk = enemy?.sunk.some((s) => s.includes(i));
    if (shot === 'hit' || sunk) return { mark: '×', aria: sunk ? t('games.bs.sunkShip') : t('games.bs.hit'), style: { background: sunk ? '#7F1D1D' : '#B42323', color: '#FFFFFF' } };
    if (shot === 'miss') return { mark: '•', aria: t('games.bs.miss'), style: { background: '#EEF2F7', color: '#5E6B7D' } };
    return { mark: '', aria: t('games.bs.unshot'), style: { background: '#DDE7F5', color: '#1E3A5F' } as CSSProperties };
  };

  return (
    <div className="flex flex-col gap-3">
      <StatusBanner title={title} hint={hint || undefined} accent={aiming ? '#1E3A5F' : '#111111'} />
      <div className="flex justify-end">
        <Countdown deadline={pub.phase === 'question' ? null : pub.deadline} />
      </div>

      <section className="flex flex-col gap-2">
        <div className="flex items-baseline justify-between">
          <h2 className="m-0 text-sm font-semibold">{t('games.bs.fleetOf', { name: enemy?.name ?? t('games.opponent') })}</h2>
          <span className="text-[13px] text-bl-ink3">
            {t('games.bs.sunkCount', { n: enemySunk, total: fleetSize })}
          </span>
        </div>
        <Grid
          label={t('games.bs.enemyBoard')}
          onCell={(i) => void act({ type: 'shoot', cell: i })}
          cells={(i) => {
            const base = enemyCell(i);
            const enabled = aiming && !enemy?.board[String(i)] && !busy;
            return {
              ...base,
              enabled,
              style: enabled ? { ...base.style, outline: '2px solid #1E3A5F', outlineOffset: -2 } : base.style,
            };
          }}
        />
      </section>

      {mySeat !== null ? (
        <section className="flex items-start gap-3.5 rounded-[14px] border border-bl-line bg-white p-3">
          <div
            role="img"
            aria-label={t('games.bs.myFleetAria', { n: me?.ships_left ?? 0 })}
            className="grid flex-none grid-cols-[repeat(6,18px)] gap-0.5"
          >
            {Array.from({ length: SIZE * SIZE }, (_, i) => {
              const st = me?.board[String(i)];
              const ship = myShips.has(i);
              const bg = st === 'hit' ? '#B42323' : st === 'miss' ? '#EEF2F7' : ship ? '#4A4A4A' : '#DDE7F5';
              return (
                <i
                  key={i}
                  className="block h-[18px] w-[18px] rounded"
                  style={{ background: bg, boxShadow: st === 'miss' ? 'inset 0 0 0 6px #EEF2F7, inset 0 0 0 9px #8C9AAD' : undefined }}
                />
              );
            })}
          </div>
          <div className="flex min-w-0 flex-col gap-1">
            <span className="text-sm font-semibold">{t('games.bs.myFleet')}</span>
            <span className="text-[13px] text-bl-ink3">
              {t('games.bs.shipsLeft', { n: me?.ships_left ?? 0, total: fleetSize })}
            </span>
            {pub.last?.result ? (
              <span className="text-[13px] leading-[1.4]">
                {pub.last.seat === mySeat ? `${t('games.you')}: ` : `${turnPlayer?.name ?? t('games.opponent')}: `}
                {pub.last.result === 'miss' ? t('games.bs.missed') : pub.last.result === 'sunk' ? t('games.bs.sank') : t('games.bs.hitExcl')}
              </span>
            ) : null}
          </div>
        </section>
      ) : null}

      {pub.phase === 'question' && pub.question ? (
        <QuestionPanel
          question={pub.question}
          canAnswer={myTurn}
          busy={busy}
          sheet
          tag={t('games.bs.tag')}
          tagStyle={{ background: '#DDE7F5', color: '#1E3A5F' }}
          onAnswer={(answer) => void act(answerAction(answer))}
          note={myTurn ? t('games.bs.note') : t('games.nameAnswering', { name: turnPlayer?.name ?? '' })}
        />
      ) : null}
      {!pub.last?.result ? <LastAnswer last={pub.last} /> : null}
    </div>
  );
}