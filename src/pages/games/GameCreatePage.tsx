// Бөлме ашу (дизайн: GameSetup.dc.html; geimifikatsiya §5, D46, D49, D52): ойын, режим, «Пәндер», баптаулар.
// D102: сұрақ көзі біреу — «Пәндер»: пән таңдалады, тақырып міндетті емес (бос — бүкіл пән). Сұрақ бір банктен
// гибридті іздеумен алынады, жетпесе ғана ЖИ оқулық мәтінінен құрады (дәлелімен) және ол банкте қалады.
// Мұғалім үшін тек сыныптық бөлме: ол ойнамайды, бөлмені проектордан басқарады (/teacher/games/:roomId).
import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';

import { Banner, BareScreen, Button, ErrorNote, LoadingBlock, Section, Segmented, Select, TextInput, TopBar } from '@/components/bl/ui';
import { useAuth } from '@/lib/auth-context';
import {
  GamesApiError,
  OPEN_GAMES,
  PREVIEW_CAP,
  gamesKeys,
  useGamesApi,
  type GameMode,
  type GameType,
  type SourcePreview,
} from '@/lib/games-api';
import { cn } from '@/lib/utils';

function useDebounced<T>(value: T, ms = 400): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const id = window.setTimeout(() => setDebounced(value), ms);
    return () => window.clearTimeout(id);
  }, [value, ms]);
  return debounced;
}

/** Банкте қанша сұрақ бар — бөлме ашпай-ақ көрінеді (тек метадерек: нақты бөлмеде одан көп табылуы мүмкін). */
function availabilityText(p: SourcePreview): string {
  if (p.unit === 'cards') {
    // D100: «Шпион» мен «Бункер» — сұрақ емес, элемент (тақырыпша, дәуір, ұғым) саналады; тек банктен.
    if (!p.ready) return `Элемент жеткіліксіз: ${p.available} / ${p.needed}. Тақырыпты кеңірек жазыңыз не бос қалдырыңыз.`;
    return `Дайын: ${p.available} элемент · карталар бірден құрылады.`;
  }
  const count = p.available >= PREVIEW_CAP ? `${PREVIEW_CAP}+` : String(p.available);
  if (p.generate) {
    return p.available
      ? `Банкте ${count} сұрақ табылды. Жетпейтін ${p.deficit} сұрақты ЖИ оқулықтан құрады — олар банкте қалады.`
      : `Бұл тақырыпқа сұрақты ЖИ оқулықтан құрады (${p.deficit} сұрақ) — олар банкте қалады.`;
  }
  if (!p.ready) return `Сұрақ жеткіліксіз: ${count} / ${p.needed}. Тақырыпты басқаша жазыңыз не бос қалдырыңыз.`;
  return `Дайын: ${count} сұрақ · ойын бірден басталады.`;
}

const META: Record<GameType, string> = {
  conquest: '3–6 ойыншы',
  checkers: '1 × 1 немесе ботпен',
  battleship: '1 × 1 немесе ботпен',
  debate: '1 × 1 · 3 раунд, әрқайсысы 5 мин',
  baige: '2–6 ойыншы немесе жеке жаттығу',
  auction: '1–6 ойыншы немесе жеке жаттығу',
  fact_check: '1–6 ойыншы немесе жеке жаттығу',
  escape_room: '1–6 ойыншы немесе жеке жаттығу',
  tower_defense: '1–12 ойыншы немесе жеке жаттығу',
  spyfall: '3–12 ойыншы · сыныпта не онлайн',
  bunker: '3–10 ойыншы · сыныпта не онлайн',
};

const MODE_LABEL: Record<GameType, Partial<Record<GameMode, string>>> = {
  conquest: {},
  debate: {},
  checkers: { multi: 'Сыныптаспен', bot: 'Ботпен' },
  battleship: { multi: 'Сыныптаспен', bot: 'Ботпен' },
  baige: { multi: 'Сыныптастармен', solo: 'Жеке жаттығу' },
  auction: { multi: 'Сыныптастармен', solo: 'Жеке жаттығу' },
  fact_check: { multi: 'Сыныптастармен', solo: 'Жеке жаттығу' },
  escape_room: { multi: 'Жарыс', solo: 'Жеке өту' },
  tower_defense: { multi: 'Сыныптастармен', solo: 'Жеке жаттығу' },
  spyfall: {},
  bunker: {},
};

const NOTES: Record<GameType, string> = {
  conquest: 'Әр дәуір (не §) картада бір аймақ болады. Ойын бос ұяшықтар біткенде немесе 40 минутта аяқталады.',
  checkers: 'Әр жүріс алдында сұрақ. Тас алатын жүрісте сұрақ қиынырақ.',
  battleship: 'Кемелерді өзіңіз орналастырасыз немесе автоматты түрде қойылады.',
  debate: 'Тақырып таңдалған §-тен алынады. «Жақтаймын» мен «Қарсымын» позициялары кездейсоқ беріледі.',
  baige: 'Әр сұрақ алдында шешесіз: ұпайды сақтайсыз ба, әлде тәуекел етесіз бе.',
  auction: 'Әр ойыншыда 1000 ұпай. Сұрақтың тек тақырыбы мен қиындығын көріп ставка қоясыз: дұрыс жауап ставканы еселейді, қатесі күйдіреді.',
  fact_check: 'Тұжырымға «Сенемін» не «Сенбеймін» дейсіз. Қатесін аңғарсаңыз — жарты ұпай, дұрыс түзетсеңіз — толық ұпай.',
  escape_room: 'Бес құлып кезекпен ашылады: әрқайсысы шығыс кодының бір таңбасын береді. Қате жауап — +10 секунд айыппұл.',
  tower_defense:
    'Әр толқын алдында 3 сұрақ: дұрыс жауап — +50 тиын, қатарынан дұрыс — тағы +20. Тиынға мұнара қойып, базаны (100 HP) қорғайсыз.',
  spyfall:
    'Бәріне бір құпия термин беріледі, біреуі ғана — шпион — оны білмейді. Талқылап, шпионды дауыспен табыңыз. Кемінде 3 ойыншы.',
  bunker:
    'Әр ойыншыға бір элемент беріледі. Әр раундта 1–2 сөйлеммен оны қорғайсыз, сосын ең әлсіз дәлел дауыспен шығады. Кемінде 3 ойыншы.',
};

function RadioDot({ on }: { on: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cn('box-border h-[22px] w-[22px] flex-none rounded-full bg-white', on ? 'border-[7px] border-bl-ink' : 'border-2 border-bl-field')}
    />
  );
}

export default function GameCreatePage() {
  const { gameType: legacyType } = useParams<{ gameType?: GameType }>();
  const [params] = useSearchParams();
  const { user } = useAuth();
  const isTeacher = user?.role === 'teacher';
  const api = useGamesApi();
  const navigate = useNavigate();

  const initialType = (params.get('game') as GameType | null) ?? legacyType ?? 'conquest';
  // Жабық ойын (D102: дебат) не белгісіз атау — бірінші ашық ойын.
  const [gameType, setGameType] = useState<GameType>(
    OPEN_GAMES.some((g) => g.type === initialType) ? initialType : OPEN_GAMES[0].type,
  );
  const game = OPEN_GAMES.find((g) => g.type === gameType) ?? OPEN_GAMES[0];
  const allowedModes = isTeacher ? (['multi'] as GameMode[]) : game.modes;
  const requestedMode = params.get('mode') as GameMode | null;
  const [modeChoice, setModeChoice] = useState<GameMode | null>(requestedMode);
  const mode: GameMode = modeChoice && allowedModes.includes(modeChoice) ? modeChoice : allowedModes[0];

  const subjects = useQuery({ queryKey: gamesKeys.subjects, queryFn: api.subjects });
  const [subjectId, setSubjectId] = useState<string | null>(null);
  const subject = subjects.data?.find((s) => s.subject_id === subjectId) ?? subjects.data?.[0] ?? null;
  const [topic, setTopic] = useState('');
  const [size, setSize] = useState(6);
  const [answerS, setAnswerS] = useState(30);
  const [stages, setStages] = useState(5);
  const [rounds, setRounds] = useState(8);
  const [minutes, setMinutes] = useState(10);
  const [waves, setWaves] = useState(5);
  const [talk, setTalk] = useState(4);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // D102: «Пәндер» — бір банк. Алдын ала қарау LLM мен векторсыз: тек банктің метадерегі.
  const query = useDebounced(topic.trim());
  const preview = useQuery({
    queryKey: ['games', 'preview', gameType, subject?.subject_id ?? null, query],
    queryFn: () => api.preview({ game_type: gameType, subject_id: subject?.subject_id as string, topic_query: query || null }),
    enabled: Boolean(subject),
  });
  const generating = busy && Boolean(preview.data?.generate);

  const settings: Record<string, number> =
    gameType === 'conquest'
      ? { size, answer_s: answerS }
      : gameType === 'baige'
        ? { stages }
        : gameType === 'auction' || gameType === 'fact_check'
          ? { rounds }
          : gameType === 'escape_room'
            ? { minutes }
            : gameType === 'tower_defense'
              ? { waves }
              : gameType === 'spyfall'
                ? { minutes: talk }
                : gameType === 'debate' || gameType === 'bunker'
                  ? {}
                  : { answer_s: answerS };

  const previewMatches = query === topic.trim();
  const canCreate = Boolean(subject) && previewMatches && Boolean(preview.data?.ready);

  const create = async () => {
    if (!canCreate || !subject) return;
    setBusy(true);
    setError(null);
    try {
      const view = await api.createRoom({
        game_type: gameType,
        mode,
        settings,
        subject_id: subject.subject_id,
        topic_query: topic.trim() || null,
      });
      navigate(isTeacher ? `/teacher/games/${view.room.room_id}` : `/games/rooms/${view.room.room_id}`, { replace: true });
    } catch (err) {
      setError(err instanceof GamesApiError ? err.message : 'Бөлме ашылмады.');
    } finally {
      setBusy(false);
    }
  };

  const seg = (values: number[], value: number, onChange: (v: number) => void, label: string, suffix = '') => (
    <Segmented
      label={label}
      size="sm"
      value={String(value)}
      onChange={(id) => onChange(Number(id))}
      options={values.map((v) => ({ id: String(v), label: `${v}${suffix}` }))}
    />
  );

  return (
    <BareScreen
      header={<TopBar back={isTeacher ? '/teacher' : '/games'} backLabel="Ойындарға оралу" title={isTeacher ? 'Сыныпқа бөлме ашу' : 'Бөлме ашу'} />}
      footer={
        canCreate ? (
          <Button onClick={() => void create()} loading={busy}>
            {generating ? 'Сұрақтар құрылып жатыр…' : busy ? 'Ашылуда…' : mode === 'multi' ? 'Бөлме ашу' : 'Бастау'}
          </Button>
        ) : (
          <Button disabled>
            {!subject
              ? 'Пәнді таңдаңыз'
              : preview.isFetching || !previewMatches
                ? 'Тексерілуде…'
                : preview.data?.unit === 'cards'
                  ? 'Элемент жеткіліксіз'
                  : 'Сұрақ жеткіліксіз'}
          </Button>
        )
      }
    >
      <div className="flex flex-col gap-5 px-4 pb-5 pt-2">
        <Section label="Ойын">
          <div role="radiogroup" aria-label="Ойын" className="flex flex-col overflow-hidden rounded-2xl border border-bl-line bg-white [&>*+*]:border-t [&>*+*]:border-bl-soft">
            {OPEN_GAMES.map((g) => {
              const on = g.type === gameType;
              return (
                <button
                  key={g.type}
                  type="button"
                  role="radio"
                  aria-checked={on}
                  onClick={() => {
                    setGameType(g.type);
                    setModeChoice(null);
                  }}
                  className={cn('flex min-h-[60px] w-full items-center gap-3 border-0 px-4 py-2.5 text-left text-bl-ink', on ? 'bg-[#F1EFEA]' : 'bg-white')}
                >
                  <span className="flex flex-1 flex-col gap-0.5">
                    <span className="text-[15px] font-semibold">{g.title}</span>
                    <span className="text-[13px] text-bl-ink2">{META[g.type]}</span>
                  </span>
                  <RadioDot on={on} />
                </button>
              );
            })}
          </div>
        </Section>

        {allowedModes.length > 1 ? (
          <Section label="Кіммен ойнайсыз">
            <Segmented<GameMode>
              label="Режим"
              value={mode}
              onChange={setModeChoice}
              options={allowedModes.map((m) => ({ id: m, label: MODE_LABEL[gameType][m] ?? m }))}
            />
          </Section>
        ) : null}

        <Section label="Пәндер">
          {subjects.isLoading ? <LoadingBlock rows={2} /> : null}
          {subjects.isError ? <ErrorNote error={subjects.error} onRetry={() => subjects.refetch()} /> : null}
          {subjects.data && !subjects.data.length ? (
            <Banner tone="info">Пәндер әлі жоқ: оқулық не сұрақ банкі қосылғанда осында шығады.</Banner>
          ) : null}
          {subjects.data?.length ? (
            <>
              <label htmlFor="game-subject" className="sr-only">
                Пән
              </label>
              <Select
                id="game-subject"
                className="h-12"
                value={subject?.subject_id ?? ''}
                onChange={(e) => {
                  setSubjectId(e.target.value);
                  setError(null);
                }}
              >
                {subjects.data.map((s) => (
                  <option key={s.subject_id} value={s.subject_id}>
                    {s.title}
                  </option>
                ))}
              </Select>
              <label htmlFor="game-topic" className="sr-only">
                Тақырып
              </label>
              <TextInput
                id="game-topic"
                className="h-12 text-[15px]"
                placeholder="Тақырып (міндетті емес): бос қалса, бүкіл пән"
                maxLength={200}
                autoComplete="off"
                value={topic}
                onChange={(e) => {
                  setTopic(e.target.value);
                  setError(null);
                }}
              />
            </>
          ) : null}
        </Section>

        {subject ? (
          <p className="m-0 text-sm leading-[1.4] text-bl-ink2" aria-live="polite">
            {preview.isError
              ? preview.error instanceof GamesApiError
                ? preview.error.message
                : 'Сұрақ санын тексеру мүмкін болмады.'
              : preview.data && previewMatches
                ? availabilityText(preview.data)
                : 'Сұрақ саны тексерілуде…'}
          </p>
        ) : null}
        {generating ? (
          <Banner tone="info">ЖИ оқулықтан сұрақ құрып жатыр. Бұл бір рет қана, шамамен жарты минут алады.</Banner>
        ) : null}

        {gameType === 'conquest' ? (
          <section className="flex flex-col gap-3.5 rounded-2xl border border-bl-line bg-white p-4">
            <div className="flex flex-col gap-2">
              <span className="text-[13px] text-bl-ink2">Карта</span>
              <Segmented
                label="Карта өлшемі"
                size="sm"
                value={String(size)}
                onChange={(id) => setSize(Number(id))}
                options={[5, 6, 7].map((n) => ({ id: String(n), label: `${n} × ${n}` }))}
              />
            </div>
            <div className="flex flex-col gap-2">
              <span className="text-[13px] text-bl-ink2">Сұраққа уақыт, секунд</span>
              {seg([20, 30, 45, 60], answerS, setAnswerS, 'Сұраққа уақыт')}
            </div>
          </section>
        ) : null}
        {gameType === 'checkers' || gameType === 'battleship' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">Сұраққа уақыт, секунд</span>
            {seg([20, 30, 45, 60], answerS, setAnswerS, 'Сұраққа уақыт')}
          </section>
        ) : null}
        {gameType === 'baige' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">Кезең саны · әр кезеңде 5 сұрақ</span>
            {seg([3, 4, 5, 6, 7], stages, setStages, 'Кезең саны')}
          </section>
        ) : null}
        {gameType === 'auction' || gameType === 'fact_check' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">Раунд саны</span>
            {seg([5, 8, 10, 12], rounds, setRounds, 'Раунд саны')}
          </section>
        ) : null}
        {gameType === 'escape_room' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">Бөлмеден шығуға уақыт, минут</span>
            {seg([5, 10, 15], minutes, setMinutes, 'Уақыт')}
          </section>
        ) : null}
        {gameType === 'tower_defense' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">Толқын саны · соңғысында бас жау</span>
            {seg([5, 6], waves, setWaves, 'Толқын саны')}
          </section>
        ) : null}
        {gameType === 'spyfall' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">Талқылау уақыты, минут</span>
            {seg([3, 4, 5, 6], talk, setTalk, 'Талқылау уақыты')}
          </section>
        ) : null}

        <p className="m-0 text-[13px] leading-[1.45] text-bl-ink2">{NOTES[gameType]}</p>
        {error ? <Banner tone="bad">{error}</Banner> : null}
      </div>
    </BareScreen>
  );
}
