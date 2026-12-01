// @vitest-environment jsdom
// D104: ойындағы емтихан форматтары — сұрақ панелі емтиханның дайын экранын көрсетеді, жауап пішінімен жіберіледі;
// «Сенемін — Сенбеймін» банктің «дұрыс/бұрыс» тапсырмасында «Сенбеймін»-ді бірден жібереді.
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import AuctionView from '@/components/games/AuctionView';
import FactCheckView from '@/components/games/FactCheckView';
import { answerAction, isTask } from '@/components/games/GameUi';
import { mergeOwn, mergeShared, type RoomView } from '@/lib/games-api';

const ME = 'u0';
const LATER = new Date(Date.now() + 60_000).toISOString();
const player = { id: ME, seat: 0, name: 'Әлия', left: false };

function roomView(game: string, pub: Record<string, unknown>, priv: Record<string, unknown>): RoomView {
  return {
    room: {
      room_id: 'r1', game_type: game as RoomView['room']['game_type'], mode: 'solo', status: 'playing', join_code: null,
      host_role: 'student', scope: { subject_id: null, book: null, labels: [] }, settings: {}, min_players: 1,
      max_players: 1, players: [{ seat: 0, name: 'Әлия', left: false, user_id: ME }], created_at: null, started_at: null,
    },
    version: 1,
    public: { game, deadline: LATER, ...pub } as RoomView['public'],
    private: priv,
    me: { user_id: ME, seat: 0, left: false },
  };
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('Ойындағы емтихан форматтары', () => {
  const sequence = {
    qid: 'q1', paragraph: '§5 Абылай хан', difficulty: 2, stem: 'Ретімен орналастыр', options: [], to: [ME],
    deadline: LATER, answered: [], format: 'sequence',
    content: { stem: 'Оқиғаларды ретімен орналастыр', steps: [{ id: 's1', text: 'Аңырақай шайқасы' }, { id: 's2', text: 'Қазақ хандығы' }] },
  };
  const pub = {
    phase: 'answer', rounds: 8, round: 1, min_bet: 50, granted: [], last: null,
    lot: { paragraph: '§5 Абылай хан', difficulty: 2, tier: 'Орташа' }, players: [{ ...player, balance: 1000, bet_placed: true }],
    question: sequence,
  };

  it('реттілік тапсырмасы емтихан экранымен көрсетіліп, жауабы пішінімен жіберіледі', () => {
    const act = vi.fn().mockResolvedValue(undefined);
    render(<AuctionView view={roomView('auction', pub, { balance: 1000, my_bet: 100 })} act={act} busy={false} />);
    expect(screen.getByText('Оқиғаларды ретімен орналастыр')).toBeInTheDocument();
    expect(screen.getByText('Аңырақай шайқасы')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Бекіту' }));
    expect(act).toHaveBeenCalledWith({ type: 'answer', answer: { order: ['s1', 's2'] } });
  });

  it('тест бұрынғыша нұсқамен жіберіледі', () => {
    expect(answerAction('b')).toEqual({ type: 'answer', option: 'b' });
    expect(answerAction({ verdict: false })).toEqual({ type: 'answer', answer: { verdict: false } });
    expect(isTask({ format: 'mcq', content: undefined })).toBe(false);
    expect(isTask({ format: 'socratic', content: {} })).toBe(false);      // ЖИ форматы ойында жоқ
    expect(isTask({ format: 'priority', content: {} })).toBe(true);
  });
});

describe('Әр ойыншы өз тілінде (D104)', () => {
  const base = roomView('baige', { phase: 'question', question: { stem: 'kk?' } }, {});

  it('жеке арнадағы аударылған көріністі ортақ арна қайта жазбайды', () => {
    const own = mergeOwn(base, { room_id: 'r1', version: 2, private: { riding: true }, public: { game: 'baige', phase: 'question', deadline: null, question: { stem: 'ru?' } } });
    expect(own?.public?.question).toEqual({ stem: 'ru?' });
    const shared = mergeShared(own as RoomView, { room_id: 'r1', version: 2, status: 'playing', room: base.room, public: { game: 'baige', phase: 'question', deadline: null, question: { stem: 'kk?' } } });
    expect(shared?.public?.question).toEqual({ stem: 'ru?' });
    const next = mergeShared(own as RoomView, { room_id: 'r1', version: 3, status: 'playing', room: base.room, public: { game: 'baige', phase: 'question', deadline: null, question: { stem: 'kk2?' } } });
    expect(next?.public?.question).toEqual({ stem: 'kk2?' });   // жаңа нұсқа — жеке аударма келгенше
  });

  it('тілі бірдей ойыншыда ортақ көрініс бұрынғыша', () => {
    const own = mergeOwn(base, { room_id: 'r1', version: 2, private: { riding: true } });
    expect(own?.public).toBe(base.public);
    const shared = mergeShared(own as RoomView, { room_id: 'r1', version: 2, status: 'playing', room: base.room, public: { game: 'baige', phase: 'question', deadline: null, question: { stem: 'kk!' } } });
    expect(shared?.public?.question).toEqual({ stem: 'kk!' });
  });
});

describe('Сенемін — Сенбеймін: банктің «дұрыс/бұрыс» тапсырмасы', () => {
  it('түзету нұсқасы жоқ — «Сенбеймін» бірден жіберіледі', () => {
    const act = vi.fn().mockResolvedValue(undefined);
    const pub = {
      phase: 'question', rounds: 8, round: 1, last: null, points: { true: 100, spot: 50, bonus: 50 },
      players: [{ ...player, score: 0, answered: false }],
      statement: { qid: 's1', paragraph: '§5', difficulty: 2, stem: 'Тұжырымды тексер', claim: 'Абылай 1811 жылы туған.', options: [], to: [ME], deadline: LATER, answered: [] },
    };
    render(<FactCheckView view={roomView('fact_check', pub, { score: 0, my_answer: null })} act={act} busy={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Сенбеймін' }));
    expect(act).toHaveBeenCalledWith({ type: 'verdict', choice: 'false' });
  });
});
