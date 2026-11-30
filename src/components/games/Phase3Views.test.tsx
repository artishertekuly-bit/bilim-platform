// @vitest-environment jsdom
// D100: Games 3-кезең — тауер дефенс (мұнара, толқын анимациясы), шпион (жеке рөл, болжау, дауыс),
// бункер (дәлел, дауыс, бақылаушы), каталог, лобби (кемінде 3 ойыншы) және подиумның «құлып» өлшемі.
import '@testing-library/jest-dom/vitest';
import { act as rtlAct, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import BunkerView from '@/components/games/BunkerView';
import { Podium } from '@/components/games/RoomParts';
import SpyfallView from '@/components/games/SpyfallView';
import TowerDefenseView from '@/components/games/TowerDefenseView';
import { GAMES, GAME_TITLE, MIN_PLAYERS_HINT, type RoomView } from '@/lib/games-api';
import { FINISH_TITLE, frameAt, scoreUnit, type WaveTimeline } from '@/lib/games-ui';
import GameRoomPage from '@/pages/games/GameRoomPage';

const live = vi.hoisted(() => ({ data: null as unknown }));
vi.mock('@/lib/games-api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/games-api')>();
  return {
    ...actual,
    useGamesApi: () => ({ act: vi.fn(), start: vi.fn(), leave: vi.fn() }),
    useLiveRoom: () => ({ data: live.data, isLoading: false, error: null, refetch: vi.fn(), setView: vi.fn() }),
  };
});

const ME = 'u0';
const LATER = new Date(Date.now() + 60_000).toISOString();
const PLAYERS = [
  { seat: 0, name: 'Әлия', left: false, user_id: ME },
  { seat: 1, name: 'Дәулет', left: false, user_id: 'u1' },
  { seat: 2, name: 'Жанар', left: false, user_id: 'u2' },
];

function roomView(game: string, pub: Record<string, unknown>, priv: Record<string, unknown>, extra: Partial<RoomView['room']> = {}): RoomView {
  return {
    room: {
      room_id: 'r1', game_type: game as RoomView['room']['game_type'], mode: 'multi', status: 'playing', join_code: 'ABC234',
      host_role: 'student', scope: { subject_id: null, book: null, labels: [] }, settings: {}, min_players: 3,
      max_players: 12, players: PLAYERS, created_at: null, started_at: null, is_host: true, ...extra,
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
  vi.useRealTimers();
});

describe('Каталог пен подиум', () => {
  it('үш жаңа ойын тізімде, атаулары қазақша', () => {
    expect(GAMES.map((g) => g.type)).toEqual(expect.arrayContaining(['tower_defense', 'spyfall', 'bunker']));
    expect([GAME_TITLE.tower_defense, GAME_TITLE.spyfall, GAME_TITLE.bunker]).toEqual(['Тауер дефенс', 'Шпион', 'Бункер']);
    expect(GAMES.find((g) => g.type === 'tower_defense')?.modes).toEqual(['multi', 'solo']);
    expect(GAMES.find((g) => g.type === 'spyfall')?.modes).toEqual(['multi']);
    expect(FINISH_TITLE.bunker).toBe('Бункер жабылды');
    expect(MIN_PLAYERS_HINT.spyfall).toMatch(/кемінде 3/);
  });

  it('эскейп румның подиумында «құлып», қалғанында «ұпай»', () => {
    const rows = [1, 2, 3].map((place) => ({ place, name: `О${place}`, seat: place - 1, score: 6 - place }));
    render(<Podium rows={rows} unit={scoreUnit('escape_room')} />);
    expect(screen.getByText('5 құлып')).toBeInTheDocument();
    expect(screen.queryByText(/ұпай/)).not.toBeInTheDocument();
    expect(scoreUnit('tower_defense')).toBe('points');
  });
});

describe('Лобби', () => {
  function renderRoom(view: RoomView) {
    live.data = view;
    return render(
      <MemoryRouter initialEntries={['/games/rooms/r1']}>
        <Routes>
          <Route path="/games/rooms/:roomId" element={<GameRoomPage />} />
        </Routes>
      </MemoryRouter>,
    );
  }

  it('«Шпион» 3 ойыншыға жетпесе басталмайды, түсініктеме көрінеді', () => {
    renderRoom(roomView('spyfall', {}, {}, { status: 'lobby', players: PLAYERS.slice(0, 2) }));
    expect(screen.getByRole('button', { name: 'Кемінде 3 ойыншы керек' })).toBeDisabled();
    expect(screen.getByText(/«Шпион» кемінде 3 ойыншымен басталады/)).toBeInTheDocument();
  });

  it('3 ойыншы жиналса — «Бастау», түсініктеме жоқ', () => {
    renderRoom(roomView('bunker', {}, {}, { status: 'lobby' }));
    expect(screen.getByRole('button', { name: 'Бастау' })).toBeEnabled();
    expect(screen.queryByText(/«Бункер» кемінде 3/)).not.toBeInTheDocument();
  });
});

// ------------------------------------------------------------------ тауер дефенс

const LAYOUT = {
  path: [[0, 1], [1, 1], [2, 1], [3, 1], [3, 2]],
  slots: [[2, 3], [5, 4], [5, 6], [9, 4], [9, 0], [5, 2]],
  grid: [12, 7],
  towers: {
    arrow: { name: 'Мұнара', cost: 100, upgrade: [70, 110], range: 2.2, every: 1, dmg: [9, 14, 20] },
    frost: { name: 'Баяулатқыш', cost: 80, upgrade: [60, 90], range: 2, every: 2, dmg: [3, 5, 7] },
    cannon: { name: 'Зеңбірек', cost: 150, upgrade: [100, 150], range: 2.6, every: 3, dmg: [16, 26, 35] },
  },
  base_hp: 100, quiz_per_wave: 3, coin_correct: 50, coin_streak: 20, leak_dmg: [8, 30],
};
const TD_PUBLIC = { phase: 'playing', waves: 5, layout: LAYOUT, players: [{ seat: 0, name: 'Әлия', left: false, wave: 0, hp: 100, score: 0, status: 'prep' }] };
const QUESTION = { qid: 'q1', paragraph: 'Хандық', difficulty: 1, stem: 'Хандық қай жылы құрылды?', options: [{ id: 'a', text: '1465' }, { id: 'b', text: '1511' }], to: [ME], deadline: LATER, answered: [] };
const TIMELINE: WaveTimeline = {
  wave: 1, ticks: 6, kills: 1, leaks: 1, score: 10, hp_before: 100, hp_after: 92,
  enemies: [
    { id: 0, hp: 30, boss: false, spawn: 0, track: [0, 10, 20], end: 'dead', end_tick: 2 },
    { id: 1, hp: 30, boss: false, spawn: 2, track: [0, 10, 20, 30], end: 'leak', end_tick: 5 },
  ],
  shots: [[1, 0, [0], 15], [2, 0, [0], 15]],
};

function tdPrivate(extra: Record<string, unknown> = {}) {
  return { hp: 100, coins: 100, wave: 0, streak: 0, score: 0, status: 'prep', answered: 0, towers: {}, prep_deadline: LATER, challenge: QUESTION, feedback: null, last_wave: null, ...extra };
}

describe('Тауер дефенс', () => {
  it('ұя таңдап, тиынға жететін мұнараны қояды', () => {
    const act = vi.fn().mockResolvedValue(undefined);
    render(<TowerDefenseView view={roomView('tower_defense', TD_PUBLIC, tdPrivate())} act={act} busy={false} />);
    expect(screen.getByRole('meter', { name: 'База: 100/100 HP' })).toBeInTheDocument();
    expect(screen.getByLabelText('Тиын: 100')).toBeInTheDocument();
    expect(screen.getByText('Сұрақ 1/3 · +50 тиын')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '1-ұя: бос' }));
    expect(screen.getByRole('button', { name: /Зеңбірек/ })).toBeDisabled();       // 150 > 100 тиын
    fireEvent.click(screen.getByRole('button', { name: /Мұнара/ }));
    expect(act).toHaveBeenCalledWith({ type: 'place', cell: 0, option: 'arrow' });
    fireEvent.click(screen.getByRole('button', { name: 'Толқынды бастау' }));
    expect(act).toHaveBeenCalledWith({ type: 'launch' });
  });

  it('бар мұнараны жетілдіреді', () => {
    const act = vi.fn().mockResolvedValue(undefined);
    const priv = tdPrivate({ coins: 80, towers: { 2: { type: 'frost', level: 1 } } });
    render(<TowerDefenseView view={roomView('tower_defense', TD_PUBLIC, priv)} act={act} busy={false} />);
    fireEvent.click(screen.getByRole('button', { name: '3-ұя: Баяулатқыш, 1-деңгей' }));
    fireEvent.click(screen.getByRole('button', { name: 'Жетілдіру · 60 тиын' }));
    expect(act).toHaveBeenCalledWith({ type: 'upgrade', cell: 2 });
  });

  it('жаңа толқын келгенде уақыт сызығы ойнатылады, өткізуге болады', () => {
    vi.useFakeTimers();
    const view = roomView('tower_defense', TD_PUBLIC, tdPrivate());
    const { rerender } = render(<TowerDefenseView view={view} act={vi.fn()} busy={false} />);
    rerender(<TowerDefenseView view={{ ...view, private: tdPrivate({ wave: 1, hp: 92, last_wave: TIMELINE, challenge: null }) }} act={vi.fn()} busy={false} />);
    rtlAct(() => {
      vi.advanceTimersByTime(200);
    });
    expect(screen.queryByRole('button', { name: 'Толқынды бастау' })).not.toBeInTheDocument();   // анимация кезінде жоқ
    fireEvent.click(screen.getByRole('button', { name: 'Анимацияны өткізу' }));
    expect(screen.getByRole('button', { name: 'Толқынды бастау' })).toBeInTheDocument();
    expect(screen.getByText(/1-толқын: 1 жау жойылды, 1 жау базаға жетті \(−8 HP\)/)).toBeInTheDocument();
  });

  it('frameAt: орны, HP үлесі, базаға жеткен зақым', () => {
    const at2 = frameAt(TIMELINE, 2, [8, 30]);
    expect(at2.enemies.map((e) => [e.id, e.pos])).toEqual([[0, 2], [1, 0]]);
    expect(at2.enemies[0].share).toBe(0);
    expect(at2.shots).toHaveLength(1);
    expect(frameAt(TIMELINE, 6, [8, 30]).hp).toBe(92);
  });
});

// ------------------------------------------------------------------ шпион

const CANDIDATES = [{ id: 'c1', text: 'Абылай хан' }, { id: 'c2', text: 'Тәуке хан' }, { id: 'c3', text: 'Қасым хан' }];
const SPY_PUBLIC = {
  phase: 'discussion', feed: [{ seat: 1, text: 'Бұл XVIII ғасыр ма?', hidden: false }, { seat: 2, text: null, hidden: true }], called_by: null,
  players: PLAYERS.map((p) => ({ seat: p.seat, name: p.name, left: false, voted: false })),
};

describe('Шпион', () => {
  it('азамат терминді көреді, «Сөзді табу» жоқ; хабар мен дауысқа шақыру', () => {
    const act = vi.fn().mockResolvedValue(undefined);
    const priv = { role: 'citizen', term: 'Абылай хан', category: 'Қазақ хандары', candidates: CANDIDATES, can_guess: false, feed_left: 3 };
    render(<SpyfallView view={roomView('spyfall', SPY_PUBLIC, priv)} act={act} busy={false} />);
    expect(screen.getByTestId('secret-term')).toHaveTextContent('Абылай хан');
    expect(screen.getByText('Санат: Қазақ хандары')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Сөзді табу' })).not.toBeInTheDocument();
    expect(screen.getByText('хабар модерациядан өтпеді')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Хабар'), { target: { value: 'Ол хан ба?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Жіберу' }));
    expect(act).toHaveBeenCalledWith({ type: 'submit', text: 'Ол хан ба?' });
    fireEvent.click(screen.getByRole('button', { name: 'Дауыс беруді бастау' }));
    expect(act).toHaveBeenCalledWith({ type: 'call_vote' });
    fireEvent.click(screen.getByRole('button', { name: 'Картаны жасыру' }));
    expect(screen.queryByTestId('secret-term')).not.toBeInTheDocument();
  });

  it('шпион терминді көрмейді, үміткерден болжайды', () => {
    const act = vi.fn().mockResolvedValue(undefined);
    const priv = { role: 'spy', category: 'Қазақ хандары', candidates: CANDIDATES, can_guess: true, feed_left: 3 };
    render(<SpyfallView view={roomView('spyfall', SPY_PUBLIC, priv)} act={act} busy={false} />);
    expect(screen.queryByTestId('secret-term')).not.toBeInTheDocument();
    expect(screen.getByText('Сіз — шпионсыз')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Сөзді табу' }));
    fireEvent.click(within(screen.getByRole('region', { name: 'Сөзді табу' })).getByRole('button', { name: 'Қасым хан' }));
    expect(act).toHaveBeenCalledWith({ type: 'guess', option: 'c3' });
  });

  it('дауыс: өзіне бере алмайды, басқаны таңдайды', () => {
    const act = vi.fn().mockResolvedValue(undefined);
    const pub = { ...SPY_PUBLIC, phase: 'voting', feed: [] };
    render(<SpyfallView view={roomView('spyfall', pub, { role: 'citizen', term: 'Абылай хан', category: 'Хандар', candidates: CANDIDATES, my_vote: null })} act={act} busy={false} />);
    const region = within(screen.getByRole('region', { name: 'Шпион кім?' }));
    expect(region.getByRole('button', { name: /Сіз/ })).toBeDisabled();
    fireEvent.click(region.getByRole('button', { name: /Жанар/ }));
    expect(act).toHaveBeenCalledWith({ type: 'vote', seat: 2 });
  });

  it('соңында сөз бен шпион ашылады (жеке көріністен)', () => {
    const pub = { ...SPY_PUBLIC, phase: 'finished', outcome: { winner: 'citizens', how: 'caught' } };
    render(<SpyfallView view={roomView('spyfall', pub, { role: 'citizen', reveal: { term: 'Абылай хан', spy_seat: 1, guess: 'Тәуке хан' } })} act={vi.fn()} busy={false} />);
    expect(screen.getByText('Азаматтар жеңді')).toBeInTheDocument();
    expect(screen.getByText('Абылай хан')).toBeInTheDocument();
    expect(screen.getByText('Дәулет')).toBeInTheDocument();
  });
});

// ------------------------------------------------------------------ бункер

const ROLE = { title: 'Алтын Орда', strength: 'Дерек: 1243 ж. құрылды', flaw: 'Дерегі аз' };
const BUNKER_PUBLIC = {
  phase: 'pitch', round: 1, max_rounds: 4, target: 2, eliminated: [], last_round: null,
  scenario: { title: 'Тарихи мұрағат апаты', text: 'Мұрағатты өрт шалды.' },
  players: PLAYERS.map((p, i) => ({ seat: p.seat, name: p.name, left: false, alive: true, title: `Элемент ${i}`, submitted: false, voted: false })),
};

describe('Бункер', () => {
  it('дәлел кезеңі: өз элементі және дәлелді жіберу', () => {
    const act = vi.fn().mockResolvedValue(undefined);
    render(<BunkerView view={roomView('bunker', BUNKER_PUBLIC, { role: ROLE, alive: true, can_pitch: true })} act={act} busy={false} />);
    expect(screen.getByText('Бункерге 2 элемент сыяды · қазір 3')).toBeInTheDocument();
    expect(screen.getByText('Алтын Орда')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Неге дәл сіздің элементіңіз/), { target: { value: 'Ұлы Жібек жолын біріктірді.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Дәлелді жіберу' }));
    expect(act).toHaveBeenCalledWith({ type: 'submit', text: 'Ұлы Жібек жолын біріктірді.' });
  });

  it('дауыс кезеңі: өзіне дауыс батырмасы жоқ, басқаны шығаруға дауыс', () => {
    const act = vi.fn().mockResolvedValue(undefined);
    const pitches = PLAYERS.map((p, i) => ({ seat: p.seat, title: `Элемент ${i}`, strength: 'Күшті', flaw: 'Әлсіз', text: `Дәлел ${i}`, hidden: i === 2, missing: false }));
    render(<BunkerView view={roomView('bunker', { ...BUNKER_PUBLIC, phase: 'vote', pitches }, { role: ROLE, alive: true, can_vote: true, my_vote: null })} act={act} busy={false} />);
    expect(screen.getAllByRole('button', { name: 'Шығаруға дауыс' })).toHaveLength(2);
    expect(screen.getByText('Дәлел модерациядан өтпеді')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'Шығаруға дауыс' })[0]);
    expect(act).toHaveBeenCalledWith({ type: 'vote', seat: 1 });
  });

  it('шыққан ойыншы бақылайды; соңында аман қалғандар көрінеді', () => {
    const last = { round: 1, eliminated_seat: 0, tie: false, tally: { 0: 2 } };
    const { unmount } = render(<BunkerView view={roomView('bunker', { ...BUNKER_PUBLIC, round: 2, last_round: last }, { role: ROLE, alive: false })} act={vi.fn()} busy={false} />);
    expect(screen.getByText('Сіз бункерден шықтыңыз: енді тек бақылайсыз.')).toBeInTheDocument();
    expect(screen.getByText('1-раунд: сіз бункерден шықтыңыз.')).toBeInTheDocument();
    unmount();
    const survivors = [{ seat: 1, title: 'Элемент 1', strength: 'Күшті', flaw: 'Әлсіз', text: 'Соңғы дәлел', hidden: false, missing: false }];
    render(<BunkerView view={roomView('bunker', { ...BUNKER_PUBLIC, phase: 'finished', survivors }, { role: ROLE, alive: false })} act={vi.fn()} busy={false} />);
    expect(screen.getByText('Бункерде аман қалғандар')).toBeInTheDocument();
    expect(screen.getByText('«Соңғы дәлел»')).toBeInTheDocument();
  });
});
