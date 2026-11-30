// «Бункер» (D100): апат сценарийі, әр ойыншыда бір элемент. Раунд: дәлел (60 с) → дауыс (30 с, өзіңе дауыс жоқ).
// Элемент атауы бәріне көрінеді; күшті/әлсіз жағы мен дәлелдер дауыс кезеңінде ашылады. Шыққандар бақылайды.
import { useState } from 'react';

import { Countdown } from '@/components/games/GameUi';
import { nameBySeat, type GameViewProps } from '@/components/games/types';
import { useT } from '@/i18n';
import { SEAT_COLORS } from '@/lib/games-api';
import { cn } from '@/lib/utils';

interface Role { title: string; strength: string; flaw: string }
interface PitchRow extends Role { seat: number; text: string | null; hidden: boolean; missing: boolean }
interface Survivor { seat: number; name: string; left: boolean; alive: boolean; title: string; submitted: boolean; voted: boolean }
interface BunkerPublic {
  phase: 'pitch' | 'vote' | 'finished';
  deadline: string | null;
  round: number;
  max_rounds: number;
  target: number;
  scenario: { title: string; text: string };
  players: Survivor[];
  eliminated: { round: number; seat: number; left: boolean }[];
  last_round: { round: number; eliminated_seat: number | null; tie: boolean; tally: Record<string, number> } | null;
  pitches?: PitchRow[];
  survivors?: PitchRow[];
}
interface BunkerPrivate {
  role?: Role;
  alive?: boolean;
  submitted?: boolean;
  my_pitch?: string | null;
  my_vote?: number | null;
  can_pitch?: boolean;
  can_vote?: boolean;
}

function PitchText({ row }: { row: PitchRow }) {
  const { t } = useT();
  if (row.hidden) return <span className="text-bl-ink2">{t('games.bunker.hidden')}</span>;
  if (row.missing || !row.text) return <span className="text-bl-ink2">{t('games.bunker.missing')}</span>;
  return <span>«{row.text}»</span>;
}

function RoleLines({ role }: { role: Role }) {
  return (
    <>
      <span className="text-[13px] leading-[1.4]">
        <b>+</b> {role.strength}
      </span>
      <span className="text-[13px] leading-[1.4] text-bl-ink3">
        <b>−</b> {role.flaw}
      </span>
    </>
  );
}

export default function BunkerView({ view, act, busy }: GameViewProps) {
  const { t } = useT();
  const pub = view.public as unknown as BunkerPublic;
  const priv = view.private as BunkerPrivate;
  const mySeat = view.me.seat;
  const isPlayer = mySeat !== null && !view.me.left && priv.role !== undefined;
  const [text, setText] = useState('');
  const alive = pub.players.filter((p) => p.alive).length;
  const last = pub.last_round;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-baseline justify-between gap-2 text-[13px] text-bl-ink3">
        <span className="font-semibold text-bl-ink">
          {pub.phase === 'finished' ? t('games.over.bunker') : `${t('games.round', { n: pub.round })} · ${pub.phase === 'pitch' ? t('games.bunker.pitch') : t('games.bunker.vote')}`}
        </span>
        {pub.phase !== 'finished' ? <Countdown deadline={pub.deadline} /> : null}
      </div>

      <section aria-label={t('games.bunker.scenario')} className="flex flex-col gap-1.5 rounded-2xl border border-bl-line bg-white p-4">
        <span className="text-[17px] font-bold">{pub.scenario.title}</span>
        <span className="text-[14px] leading-[1.45] text-bl-ink3">{pub.scenario.text}</span>
        <span className="text-[13px] font-semibold">
          {t('games.bunker.capacity', { target: pub.target, alive })}
        </span>
      </section>

      {last && pub.phase !== 'finished' ? (
        <p role="status" className="m-0 rounded-[14px] bg-bl-bg px-3.5 py-3 text-[15px] font-semibold">
          {last.tie || last.eliminated_seat === null
            ? t('games.bunker.tie', { n: last.round })
            : last.eliminated_seat === mySeat
              ? t('games.bunker.youOut', { n: last.round })
              : t('games.bunker.out', { n: last.round, name: nameBySeat(view, last.eliminated_seat) })}
        </p>
      ) : null}

      {isPlayer && priv.role && pub.phase !== 'finished' ? (
        <section aria-label={t('games.bunker.myItem')} className={cn('flex flex-col gap-1.5 rounded-2xl border-2 bg-white p-4', priv.alive ? 'border-bl-ink' : 'border-bl-line opacity-70')}>
          <span className="text-xs font-semibold uppercase tracking-[0.04em] text-bl-ink2">{t('games.bunker.yourItem')}</span>
          <span className="text-[20px] font-bold leading-[1.2]">{priv.role.title}</span>
          <RoleLines role={priv.role} />
        </section>
      ) : null}

      {isPlayer && !priv.alive && pub.phase !== 'finished' ? (
        <p role="status" className="m-0 rounded-[14px] bg-bl-badbg px-3.5 py-3 text-[15px] font-semibold text-bl-badtext">
          {t('games.bunker.spectate')}
        </p>
      ) : null}

      {isPlayer && priv.can_pitch ? (
        <form
          className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (text.trim().length >= 5) void act({ type: 'submit', text: text.trim() });
          }}
        >
          <label htmlFor="bunker-pitch" className="text-[15px] font-semibold">
            {t('games.bunker.why')}
          </label>
          <textarea
            id="bunker-pitch"
            value={text}
            maxLength={300}
            rows={3}
            onChange={(e) => setText(e.target.value)}
            className="rounded-[12px] border border-bl-field px-3 py-2 text-[15px] leading-[1.4]"
          />
          <span className="text-right text-[12px] tabular-nums text-bl-ink2">{text.length}/300</span>
          <button type="submit" disabled={busy || text.trim().length < 5} className="h-[48px] rounded-[14px] bg-bl-btn text-[15px] font-semibold text-white disabled:opacity-50">
            {t('games.bunker.send')}
          </button>
        </form>
      ) : null}

      {isPlayer && pub.phase === 'pitch' && priv.alive && priv.submitted ? (
        <p role="status" className="m-0 rounded-[14px] bg-bl-okbg px-3.5 py-3 text-[15px] font-semibold text-[#14532D]">
          {t('games.bunker.accepted')}
        </p>
      ) : null}

      {pub.phase === 'vote' && pub.pitches ? (
        <section aria-label={t('games.bunker.args')} className="flex flex-col gap-2">
          <span className="text-[15px] font-semibold">{t('games.bunker.pickWeak')}</span>
          {pub.pitches.map((row) => {
            const me = row.seat === mySeat;
            const chosen = priv.my_vote === row.seat;
            return (
              <article key={row.seat} className={cn('flex flex-col gap-1.5 rounded-2xl border bg-white p-3', chosen ? 'border-2 border-bl-ink' : 'border-bl-line')}>
                <span className="flex items-center gap-1.5 text-[14px] font-semibold">
                  <i aria-hidden="true" className="h-2.5 w-2.5 rounded-[3px]" style={{ background: SEAT_COLORS[row.seat % SEAT_COLORS.length] }} />
                  {me ? t('games.you') : nameBySeat(view, row.seat)} · {row.title}
                </span>
                <RoleLines role={row} />
                <span className="text-[15px] leading-[1.45]">
                  <PitchText row={row} />
                </span>
                {priv.can_vote && !me ? (
                  <button
                    type="button"
                    disabled={busy}
                    aria-pressed={chosen}
                    onClick={() => void act({ type: 'vote', seat: row.seat })}
                    className={cn('h-10 self-start rounded-[10px] border px-3 text-[14px] font-semibold disabled:opacity-50', chosen ? 'border-bl-ink bg-bl-ink text-white' : 'border-bl-line bg-white')}
                  >
                    {chosen ? t('games.bunker.chosen') : t('games.bunker.voteOut')}
                  </button>
                ) : null}
              </article>
            );
          })}
        </section>
      ) : null}

      {pub.phase === 'finished' && pub.survivors ? (
        <section aria-label={t('games.bunker.survivors')} className="flex flex-col gap-2">
          <span className="text-[17px] font-bold">{t('games.bunker.survivorsTitle')}</span>
          {pub.survivors.map((row) => (
            <article key={row.seat} className="flex flex-col gap-1.5 rounded-2xl border-2 border-bl-ink bg-white p-3">
              <span className="text-[15px] font-semibold">
                {row.seat === mySeat ? t('games.you') : nameBySeat(view, row.seat)} · {row.title}
              </span>
              <RoleLines role={row} />
              <span className="text-[14px] leading-[1.45]">
                <PitchText row={row} />
              </span>
            </article>
          ))}
        </section>
      ) : null}

      <section aria-label={t('games.players')} className="flex flex-col gap-1.5 rounded-2xl border border-bl-line bg-white p-3">
        {pub.players.map((p) => (
          <div key={p.seat} className={cn('flex items-center justify-between gap-2 text-[14px]', (!p.alive || p.left) && 'opacity-50')}>
            <span className="flex min-w-0 items-center gap-1.5 font-semibold">
              <i aria-hidden="true" className="h-2.5 w-2.5 flex-none rounded-[3px]" style={{ background: SEAT_COLORS[p.seat % SEAT_COLORS.length] }} />
              <span className="truncate">
                {p.seat === mySeat ? t('games.you') : p.name} · {p.title}
              </span>
            </span>
            <span className="whitespace-nowrap text-[13px] text-bl-ink3">
              {!p.alive ? t('games.bunker.st.out') : pub.phase === 'pitch' ? (p.submitted ? t('games.bunker.st.ready') : t('games.bunker.st.writing')) : pub.phase === 'vote' ? (p.voted ? t('games.voted') : t('games.bunker.st.thinking')) : t('games.bunker.st.alive')}
            </span>
          </div>
        ))}
      </section>
    </div>
  );
}
