// «Шпион» (D100): рөл мен құпия термин тек жеке көріністе келеді, ортақ көріністе орындар ғана. Талқылау (сыныпта
// дауыстап та) → дауыс → шпион ұсталса, 20 секундтық соңғы мүмкіндік. Шпион «Сөзді табу» арқылы кез келген уақытта болжайды.
import { useState } from 'react';

import { Countdown } from '@/components/games/GameUi';
import { nameBySeat, type GameViewProps } from '@/components/games/types';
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

const PHASE: Record<SpyPublic['phase'], string> = {
  discussion: 'Талқылау',
  voting: 'Дауыс беру',
  last_guess: 'Шпионның соңғы мүмкіндігі',
  finished: 'Ойын аяқталды',
};

const OUTCOME: Record<string, string> = {
  guess_right: 'Шпион құпия сөзді тапты.',
  guess_wrong: 'Шпион сөзді қате болжады.',
  undetected: 'Шпион анықталмады.',
  caught: 'Шпион ұсталды және сөзді таба алмады.',
  spy_left: 'Шпион ойыннан шықты.',
};

export default function SpyfallView({ view, act, busy }: GameViewProps) {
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
        <section aria-label="Менің картам" className="flex flex-col gap-2 rounded-2xl border-2 border-bl-ink bg-white p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold uppercase tracking-[0.04em] text-bl-ink2">{spy ? 'Сіз — шпионсыз' : 'Сіз — азаматсыз'}</span>
            <button type="button" onClick={() => setHidden(!hidden)} className="text-[13px] font-semibold text-bl-ink2 underline">
              {hidden ? 'Картаны көрсету' : 'Картаны жасыру'}
            </button>
          </div>
          {hidden ? (
            <span className="text-[15px] text-bl-ink2">Карта жасырылды</span>
          ) : (
            <>
              {spy ? (
                <span className="text-[22px] font-bold leading-[1.2]">Құпия сөзді білмейсіз</span>
              ) : (
                <span className="text-[26px] font-bold leading-[1.15]" data-testid="secret-term">{priv.term}</span>
              )}
              <span className="text-sm text-bl-ink3">Санат: {priv.category}</span>
              <span className="text-[13px] leading-[1.45] text-bl-ink2">
                {spy
                  ? 'Сұрақ-жауаптан сөзді аңғарыңыз, бірақ өзіңізді байқатпаңыз.'
                  : 'Сөзді тура айтпаңыз: жанама сұрақпен шпионды табыңыз.'}
              </span>
            </>
          )}
        </section>
      ) : null}

      {isPlayer && candidates.length > 0 && pub.phase !== 'finished' && !showGuess ? (
        <section aria-label="Үміткер сөздер" className="flex flex-wrap gap-1.5">
          {candidates.map((c) => (
            <span key={c.id} className={cn('rounded-full border px-2.5 py-1 text-[13px]', !spy && c.text === priv.term ? 'border-bl-ink font-semibold' : 'border-bl-line text-bl-ink3')}>
              {c.text}
            </span>
          ))}
        </section>
      ) : null}

      {isPlayer && spy && priv.can_guess && pub.phase === 'discussion' && !guessing ? (
        <button type="button" onClick={() => setGuessing(true)} className="h-11 rounded-[12px] border-2 border-bl-ink bg-white text-[15px] font-semibold">
          Сөзді табу
        </button>
      ) : null}

      {showGuess ? (
        <section aria-label="Сөзді табу" className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-3">
          <span className="text-[15px] font-semibold">
            {pub.phase === 'last_guess' ? 'Сізді ұстады! Соңғы мүмкіндік: құпия сөз қайсы?' : 'Құпия сөз қайсы? Қате болжасаңыз, азаматтар жеңеді.'}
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
              Болжамнан бас тарту
            </button>
          ) : null}
        </section>
      ) : null}

      {pub.phase === 'last_guess' && !spy ? (
        <p role="status" className="m-0 rounded-[14px] bg-bl-bg px-3.5 py-3 text-[15px] font-semibold">
          {nameBySeat(view, pub.accused_seat)} ұсталды: соңғы мүмкіндік — ол құпия сөзді табуы керек.
        </p>
      ) : null}

      {pub.phase === 'discussion' || pub.feed.length ? (
        <section aria-label="Сұрақ-жауап" className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-3">
          <span className="text-xs font-semibold uppercase tracking-[0.04em] text-bl-ink2">Сұрақ-жауап</span>
          {pub.feed.length ? (
            <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
              {pub.feed.map((m, i) => (
                <li key={i} className="text-[14px] leading-[1.4]">
                  <b>{m.seat === mySeat ? 'Сіз' : nameBySeat(view, m.seat)}:</b>{' '}
                  {m.hidden ? <span className="text-bl-ink2">хабар модерациядан өтпеді</span> : m.text}
                </li>
              ))}
            </ul>
          ) : (
            <span className="text-[13px] text-bl-ink2">Сыныпта дауыстап сұраңыз немесе мұнда қысқа жазыңыз.</span>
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
                aria-label="Хабар"
                value={text}
                maxLength={160}
                onChange={(e) => setText(e.target.value)}
                placeholder="Жанама сұрақ…"
                className="h-10 min-w-0 flex-1 rounded-[10px] border border-bl-field px-3 text-[14px]"
              />
              <button type="submit" disabled={busy || text.trim().length < 2} className="h-10 rounded-[10px] bg-bl-btn px-3 text-[14px] font-semibold text-white disabled:opacity-50">
                Жіберу
              </button>
            </form>
          ) : null}
        </section>
      ) : null}

      {isPlayer && pub.phase === 'discussion' ? (
        <button type="button" disabled={busy} onClick={() => void act({ type: 'call_vote' })} className="h-[52px] rounded-[14px] border-0 bg-bl-btn text-[15px] font-semibold text-white disabled:opacity-50">
          Дауыс беруді бастау
        </button>
      ) : null}

      {pub.phase === 'voting' ? (
        <section aria-label="Шпион кім?" className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-3">
          <span className="text-[15px] font-semibold">Шпион кім? Бір ойыншыны таңдаңыз</span>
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
                  {me ? 'Сіз' : p.name}
                </span>
                <span className="text-[12px] font-normal">{p.voted ? 'дауыс берді' : ''}</span>
              </button>
            );
          })}
        </section>
      ) : null}

      {pub.phase === 'finished' && pub.outcome ? (
        <section aria-label="Нәтиже" className="flex flex-col gap-1.5 rounded-2xl border-2 border-bl-ink bg-white p-4">
          <span className="text-[20px] font-bold">{pub.outcome.winner === 'spy' ? 'Шпион жеңді' : 'Азаматтар жеңді'}</span>
          <span className="text-sm text-bl-ink3">{OUTCOME[pub.outcome.how] ?? ''}</span>
          {priv.reveal ? (
            <>
              <span className="text-[15px]">
                Құпия сөз: <b>{priv.reveal.term}</b>
              </span>
              <span className="text-[15px]">
                Шпион: <b>{priv.reveal.spy_seat === mySeat ? 'Сіз' : nameBySeat(view, priv.reveal.spy_seat)}</b>
              </span>
              {priv.reveal.guess ? <span className="text-[13px] text-bl-ink2">Шпионның болжамы: {priv.reveal.guess}</span> : null}
            </>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}
