// «Шпион» (D100): рөл мен құпия термин тек жеке көріністе келеді, ортақ көріністе орындар ғана. Талқылау (сыныпта
// дауыстап та) → дауыс → шпион ұсталса, 20 секундтық соңғы мүмкіндік. Шпион «Сөзді табу» арқылы кез келген уақытта болжайды.
import { useState } from 'react';

import { Countdown } from '@/components/games/GameUi';
import { nameBySeat, type GameViewProps } from '@/components/games/types';
import { localizedRecord, useT } from '@/i18n';
import { SEAT_COLORS } from '@/lib/games-api';
import { cn } from '@/lib/utils';

interface Suspect { seat: number; name: string; left: boolean; voted: boolean }
interface SpyPublic {
  phase: 'discussion' | 'voting' | 'last_guess' | 'finished';
  deadline: string | null;
  feed: { seat: number; text: string | null; hidden: boolean }[];
  called_by: number | null;
  players: Suspect[];
  accused_seat?: number;
  outcome?: { winner: 'spy' | 'citizens'; how: string };
}
interface SpyPrivate {
  role?: 'spy' | 'citizen';
  term?: string;
  category?: string;
  candidates?: { id: string; text: string }[];
  can_guess?: boolean;
  my_vote?: number | null;
  feed_left?: number;
  reveal?: { term: string; spy_seat: number | null; guess: string | null };
}

const PHASE: Record<SpyPublic['phase'], string> = localizedRecord({
  discussion: 'games.spy.phase.discussion',
  voting: 'games.spy.phase.voting',
  last_guess: 'games.spy.phase.last_guess',
  finished: 'games.spy.phase.finished',
});

const OUTCOME: Record<string, string> = localizedRecord({
  guess_right: 'games.spy.out.guess_right',
  guess_wrong: 'games.spy.out.guess_wrong',
  undetected: 'games.spy.out.undetected',
  caught: 'games.spy.out.caught',
  spy_left: 'games.spy.out.spy_left',
});

export default function SpyfallView({ view, act, busy }: GameViewProps) {
  const { t } = useT();
  const pub = view.public as unknown as SpyPublic;
  const priv = view.private as SpyPrivate;
  const mySeat = view.me.seat;
  const isPlayer = mySeat !== null && !view.me.left && priv.role !== undefined;
  const spy = priv.role === 'spy';
  const [text, setText] = useState('');
  const [guessing, setGuessing] = useState(false);
  const [hidden, setHidden] = useState(false);
  const candidates = priv.candidates ?? [];
  const showGuess = isPlayer && spy && Boolean(priv.can_guess) && (guessing || pub.phase === 'last_guess');

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-baseline justify-between gap-2 text-[13px] text-bl-ink3">
        <span className="font-semibold text-bl-ink">{PHASE[pub.phase]}</span>
        {pub.phase !== 'finished' ? <Countdown deadline={pub.deadline} /> : null}
      </div>

      {isPlayer && pub.phase !== 'finished' ? (
        <section aria-label={t('games.spy.myCard')} className="flex flex-col gap-2 rounded-2xl border-2 border-bl-ink bg-white p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold uppercase tracking-[0.04em] text-bl-ink2">{spy ? t('games.spy.youSpy') : t('games.spy.youCitizen')}</span>
            <button type="button" onClick={() => setHidden(!hidden)} className="text-[13px] font-semibold text-bl-ink2 underline">
              {hidden ? t('games.spy.show') : t('games.spy.hide')}
            </button>
          </div>
          {hidden ? (
            <span className="text-[15px] text-bl-ink2">{t('games.spy.hidden')}</span>
          ) : (
            <>
              {spy ? (
                <span className="text-[22px] font-bold leading-[1.2]">{t('games.spy.noWord')}</span>
              ) : (
                <span className="text-[26px] font-bold leading-[1.15]" data-testid="secret-term">{priv.term}</span>
              )}
              <span className="text-sm text-bl-ink3">{t('games.spy.category', { c: priv.category })}</span>
              <span className="text-[13px] leading-[1.45] text-bl-ink2">
                {spy
                  ? t('games.spy.spyHint')
                  : t('games.spy.citizenHint')}
              </span>
            </>
          )}
        </section>
      ) : null}

      {isPlayer && candidates.length > 0 && pub.phase !== 'finished' && !showGuess ? (
        <section aria-label={t('games.spy.candidates')} className="flex flex-wrap gap-1.5">
          {candidates.map((c) => (
            <span key={c.id} className={cn('rounded-full border px-2.5 py-1 text-[13px]', !spy && c.text === priv.term ? 'border-bl-ink font-semibold' : 'border-bl-line text-bl-ink3')}>
              {c.text}
            </span>
          ))}
        </section>
      ) : null}

      {isPlayer && spy && priv.can_guess && pub.phase === 'discussion' && !guessing ? (
        <button type="button" onClick={() => setGuessing(true)} className="h-11 rounded-[12px] border-2 border-bl-ink bg-white text-[15px] font-semibold">
          {t('games.spy.guess')}
        </button>
      ) : null}

      {showGuess ? (
        <section aria-label={t('games.spy.guess')} className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-3">
          <span className="text-[15px] font-semibold">
            {pub.phase === 'last_guess' ? t('games.spy.caughtGuess') : t('games.spy.guessQ')}
          </span>
          <div className="grid grid-cols-2 gap-1.5">
            {candidates.map((c) => (
              <button key={c.id} type="button" disabled={busy} onClick={() => void act({ type: 'guess', option: c.id })} className="min-h-10 rounded-[10px] border border-bl-line bg-white px-2 py-2 text-[14px] font-semibold disabled:opacity-50">
                {c.text}
              </button>
            ))}
          </div>
          {pub.phase === 'discussion' ? (
            <button type="button" onClick={() => setGuessing(false)} className="h-9 text-[13px] font-semibold text-bl-ink2">
              {t('games.spy.cancelGuess')}
            </button>
          ) : null}
        </section>
      ) : null}

      {pub.phase === 'last_guess' && !spy ? (
        <p role="status" className="m-0 rounded-[14px] bg-bl-bg px-3.5 py-3 text-[15px] font-semibold">
          {t('games.spy.accused', { name: nameBySeat(view, pub.accused_seat) })}
        </p>
      ) : null}

      {pub.phase === 'discussion' || pub.feed.length ? (
        <section aria-label={t('games.spy.qa')} className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-3">
          <span className="text-xs font-semibold uppercase tracking-[0.04em] text-bl-ink2">{t('games.spy.qa')}</span>
          {pub.feed.length ? (
            <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
              {pub.feed.map((m, i) => (
                <li key={i} className="text-[14px] leading-[1.4]">
                  <b>{m.seat === mySeat ? t('games.you') : nameBySeat(view, m.seat)}:</b>{' '}
                  {m.hidden ? <span className="text-bl-ink2">{t('games.spy.msgHidden')}</span> : m.text}
                </li>
              ))}
            </ul>
          ) : (
            <span className="text-[13px] text-bl-ink2">{t('games.spy.askHint')}</span>
          )}
          {isPlayer && pub.phase === 'discussion' && (priv.feed_left ?? 0) > 0 ? (
            <form
              className="flex gap-1.5"
              onSubmit={(e) => {
                e.preventDefault();
                const message = text.trim();
                if (message.length < 2) return;
                void act({ type: 'submit', text: message }).then(() => setText(''));
              }}
            >
              <input
                aria-label={t('games.spy.message')}
                value={text}
                maxLength={160}
                onChange={(e) => setText(e.target.value)}
                placeholder={t('games.spy.msgPh')}
                className="h-10 min-w-0 flex-1 rounded-[10px] border border-bl-field px-3 text-[14px]"
              />
              <button type="submit" disabled={busy || text.trim().length < 2} className="h-10 rounded-[10px] bg-bl-btn px-3 text-[14px] font-semibold text-white disabled:opacity-50">
                {t('games.send')}
              </button>
            </form>
          ) : null}
        </section>
      ) : null}

      {isPlayer && pub.phase === 'discussion' ? (
        <button type="button" disabled={busy} onClick={() => void act({ type: 'call_vote' })} className="h-[52px] rounded-[14px] border-0 bg-bl-btn text-[15px] font-semibold text-white disabled:opacity-50">
          {t('games.spy.startVote')}
        </button>
      ) : null}

      {pub.phase === 'voting' ? (
        <section aria-label={t('games.spy.who')} className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-3">
          <span className="text-[15px] font-semibold">{t('games.spy.whoPick')}</span>
          {pub.players.map((p) => {
            const me = p.seat === mySeat;
            const chosen = priv.my_vote === p.seat;
            return (
              <button
                key={p.seat}
                type="button"
                disabled={!isPlayer || me || p.left || busy}
                aria-pressed={chosen}
                onClick={() => void act({ type: 'vote', seat: p.seat })}
                className={cn('flex h-11 items-center justify-between gap-2 rounded-[10px] border px-3 text-[14px] font-semibold disabled:opacity-50', chosen ? 'border-bl-ink bg-bl-ink text-white' : 'border-bl-line bg-white')}
              >
                <span className="flex items-center gap-1.5">
                  <i aria-hidden="true" className="h-2.5 w-2.5 rounded-[3px]" style={{ background: SEAT_COLORS[p.seat % SEAT_COLORS.length] }} />
                  {me ? t('games.you') : p.name}
                </span>
                <span className="text-[12px] font-normal">{p.voted ? t('games.voted') : ''}</span>
              </button>
            );
          })}
        </section>
      ) : null}

      {pub.phase === 'finished' && pub.outcome ? (
        <section aria-label={t('exam.result.title')} className="flex flex-col gap-1.5 rounded-2xl border-2 border-bl-ink bg-white p-4">
          <span className="text-[20px] font-bold">{pub.outcome.winner === 'spy' ? t('games.spy.spyWon') : t('games.spy.citizensWon')}</span>
          <span className="text-sm text-bl-ink3">{OUTCOME[pub.outcome.how] ?? ''}</span>
          {priv.reveal ? (
            <>
              <span className="text-[15px]">
                {t('games.spy.word')} <b>{priv.reveal.term}</b>
              </span>
              <span className="text-[15px]">
                {t('games.spy.spy')} <b>{priv.reveal.spy_seat === mySeat ? t('games.you') : nameBySeat(view, priv.reveal.spy_seat)}</b>
              </span>
              {priv.reveal.guess ? <span className="text-[13px] text-bl-ink2">{t('games.spy.guessWas', { g: priv.reveal.guess })}</span> : null}
            </>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}
