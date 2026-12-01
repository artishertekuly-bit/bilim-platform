// @vitest-environment jsdom
// D102: ойын бөлмесінің сұрақ көзі біреу — «Пәндер»: пән таңдалады, тақырып міндетті емес (бос — бүкіл пән).
// «Еркін тақырып» пен «Параграфтар» жоқ; дебат уақытша жабық.
import '@testing-library/jest-dom/vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useParams } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import GameCreatePage from './GameCreatePage';

const api = {
  subjects: vi.fn(),
  preview: vi.fn(),
  createRoom: vi.fn(),
};

vi.mock('@/lib/games-api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/games-api')>();
  return { ...actual, useGamesApi: () => api };
});
vi.mock('@/lib/auth-context', () => ({ useAuth: () => ({ user: { role: 'student' } }) }));

function RoomProbe() {
  const { roomId } = useParams();
  return <p>Бөлме: {roomId}</p>;
}

function renderPage(path = '/games/new?game=baige&mode=solo') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/games/new" element={<GameCreatePage />} />
          <Route path="/games/rooms/:roomId" element={<RoomProbe />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  api.subjects.mockResolvedValue([
    { subject_id: 'kz', title: 'Қазақстан тарихы', mcq: 1655, can_generate: true },
    { subject_id: 'world', title: 'Дүниежүзі тарихы', mcq: 5064, can_generate: true },
  ]);
  api.preview.mockImplementation(async (body: { topic_query: string | null }) =>
    body.topic_query
      ? { source: 'subject', available: 4, needed: 10, deficit: 6, generate: true, ready: true, can_generate: true }
      : { source: 'subject', available: 50, needed: 10, deficit: 0, generate: false, ready: true, can_generate: true },
  );
  api.createRoom.mockResolvedValue({ room: { room_id: 'room-1' } });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('Ойын бөлмесі: «Пәндер»', () => {
  it('тақырыпсыз — бүкіл пән; «Дайын: N сұрақ · бірден басталады» жазуы жоқ', async () => {
    renderPage();
    expect(await screen.findByRole('button', { name: 'Бастау' })).toBeEnabled();
    expect(screen.queryByText(/Дайын:/)).not.toBeInTheDocument();
    expect(screen.queryByText(/бірден басталады/)).not.toBeInTheDocument();
    expect(screen.getByText('Пәндер')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Пән'), { target: { value: 'world' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Бастау' }));
    expect(await screen.findByText('Бөлме: room-1')).toBeInTheDocument();
    expect(api.createRoom).toHaveBeenCalledWith({
      game_type: 'baige', mode: 'solo', settings: { stages: 5 }, subject_id: 'world', topic_query: null,
    });
  });

  it('тақырып жазылса, жетпейтінін ЖИ оқулықтан құрады және жүктелу күйін көрсетеді', async () => {
    let finish: (value: unknown) => void = () => {};
    api.createRoom.mockImplementation(() => new Promise((resolve) => (finish = resolve)));
    renderPage();
    fireEvent.change(await screen.findByLabelText('Тақырып'), { target: { value: 'Түрік қағанаты' } });
    expect(await screen.findByText(/ЖИ оқулықтан әр деңгейдегі 6 тапсырма құрады/)).toBeInTheDocument();
    expect(api.preview).toHaveBeenLastCalledWith({ game_type: 'baige', subject_id: 'kz', topic_query: 'Түрік қағанаты' });

    fireEvent.click(await screen.findByRole('button', { name: 'Бастау' }));
    expect(await screen.findByText('Сұрақтар құрылып жатыр…')).toBeInTheDocument();
    expect(api.createRoom).toHaveBeenCalledWith(expect.objectContaining({ subject_id: 'kz', topic_query: 'Түрік қағанаты' }));
    finish({ room: { room_id: 'room-2' } });
    expect(await screen.findByText('Бөлме: room-2')).toBeInTheDocument();
  });

  it('банк жетпесе және оқулық жоқ болса, түсінікті хабар (тұйық емес)', async () => {
    api.preview.mockResolvedValue({
      source: 'subject', available: 3, needed: 10, deficit: 0, generate: false, ready: false, can_generate: false,
    });
    renderPage();
    expect(await screen.findByText(/Сұрақ жеткіліксіз: 3 \/ 10\. Тақырыпты басқаша жазыңыз не бос қалдырыңыз/)).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Сұрақ жеткіліксіз' })).toBeDisabled();
  });

  it('еркін тақырып, параграфтар және дебат жоқ', async () => {
    renderPage('/games/new?game=debate');
    expect(await screen.findByRole('button', { name: /Бөлме ашу|Бастау/ })).toBeEnabled();
    for (const gone of ['Сұрақ көзі', 'Еркін тақырып', 'Параграфтар', 'Дебат аренасы']) {
      expect(screen.queryByText(gone)).not.toBeInTheDocument();
    }
    expect(screen.getByRole('radio', { name: /Әдіс жорығы/ })).toHaveAttribute('aria-checked', 'true');   // жабық ойынның орнына
  });

  it('D99: аукцион мен эскейп рум өз баптауларымен ашылады', async () => {
    renderPage('/games/new?game=auction&mode=solo');
    fireEvent.click(await screen.findByRole('button', { name: '12' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Бастау' }));
    expect(await screen.findByText('Бөлме: room-1')).toBeInTheDocument();
    expect(api.createRoom).toHaveBeenCalledWith(
      expect.objectContaining({ game_type: 'auction', mode: 'solo', subject_id: 'kz', settings: { rounds: 12 } }),
    );
    cleanup();
    renderPage('/games/new?game=escape_room&mode=solo');
    expect(await screen.findByText(/Бес құлып кезекпен ашылады/)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: '15' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Бастау' }));
    expect(await screen.findByText('Бөлме: room-1')).toBeInTheDocument();
    expect(api.createRoom).toHaveBeenLastCalledWith(expect.objectContaining({ game_type: 'escape_room', settings: { minutes: 15 } }));
  });
});
