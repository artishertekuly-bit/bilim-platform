// Бөлме ашу (дизайн: GameSetup.dc.html; geimifikatsiya §5, D46, D49, D52): ойын, режим, «Пәндер», баптаулар.
// D102: сұрақ көзі біреу — «Пәндер»: пән таңдалады, тақырып міндетті емес (бос — бүкіл пән). Сұрақ бір банктен
// гибридті іздеумен алынады, жетпесе ғана ЖИ оқулық мәтінінен құрады (дәлелімен) және ол банкте қалады.
// Мұғалім үшін тек сыныптық бөлме: ол ойнамайды, бөлмені проектордан басқарады (/teacher/games/:roomId).
import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';

import { Banner, BareScreen, Button, ErrorNote, LoadingBlock, Section, Segmented, Select, TextInput, TopBar } from '@/components/bl/ui';
import { tr, useT, type MessageKey } from '@/i18n';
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

/** Бөлме ашпай-ақ: ЖИ сұрақ құра ма, не сұрақ жетпей ме (тек метадерек: нақты бөлмеде одан көп табылуы мүмкін).
 *  2026-12-01: «Дайын: N сұрақ · ойын бірден басталады» жазуы алынды — платформа генерация ретінде таныстырылады,
 *  сондықтан банк жеткілікті болса, ештеңе жазылмайды (null). */
function availabilityText(p: SourcePreview): string | null {
  if (p.unit === 'cards') {
    // D100: «Шпион» мен «Бункер» — сұрақ емес, элемент (тақырыпша, дәуір, ұғым) саналады; тек банктен.
    return p.ready ? null : tr('games.avail.cardsShort', { n: p.available, need: p.needed });
  }
  const count = p.available >= PREVIEW_CAP ? `${PREVIEW_CAP}+` : String(p.available);
  if (p.generate) {
    return p.available
      ? tr('games.avail.genPartial', { count, deficit: p.deficit })
      : tr('games.avail.genAll', { deficit: p.deficit });
  }
  return p.ready ? null : tr('games.avail.short', { count, need: p.needed });
}

const metaKey = (type: GameType) => `games.meta.${type}` as MessageKey;
const noteKey = (type: GameType) => `games.note.${type}` as MessageKey;

const VS_BOT = { multi: 'games.mode.classmate', bot: 'games.mode.bot' } as const;
const WITH_CLASS = { multi: 'games.mode.classmates', solo: 'games.mode.solo' } as const;
const MODE_LABEL: Record<GameType, Partial<Record<GameMode, MessageKey>>> = {
  conquest: {},
  debate: {},
  checkers: VS_BOT,
  battleship: VS_BOT,
  baige: WITH_CLASS,
  auction: WITH_CLASS,
  fact_check: WITH_CLASS,
  escape_room: { multi: 'games.mode.race', solo: 'games.mode.soloRun' },
  tower_defense: WITH_CLASS,
  spyfall: {},
  bunker: {},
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
  const { t } = useT();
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
  const previewMatches = query === topic.trim();
  const availability = preview.isError
    ? preview.error instanceof GamesApiError
      ? preview.error.message
      : t('games.create.previewFailed')
    : preview.data && previewMatches
      ? availabilityText(preview.data)
      : t('games.create.previewing');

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
      setError(err instanceof GamesApiError ? err.message : t('games.create.failed'));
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
      header={<TopBar back={isTeacher ? '/teacher' : '/games'} backLabel={t('games.backToGames')} title={isTeacher ? t('games.create.classTitle') : t('games.create.title')} />}
      footer={
        canCreate ? (
          <Button onClick={() => void create()} loading={busy}>
            {generating ? t('games.create.generating') : busy ? t('games.create.opening') : mode === 'multi' ? t('games.create.title') : t('games.start')}
          </Button>
        ) : (
          <Button disabled>
            {!subject
              ? t('games.create.pickSubject')
              : preview.isFetching || !previewMatches
                ? t('auth.checking')
                : preview.data?.unit === 'cards'
                  ? t('games.create.noCards')
                  : t('games.create.noQuestions')}
          </Button>
        )
      }
    >
      <div className="flex flex-col gap-5 px-4 pb-5 pt-2">
        <Section label={t('games.game')}>
          <div role="radiogroup" aria-label={t('games.game')} className="flex flex-col overflow-hidden rounded-2xl border border-bl-line bg-white [&>*+*]:border-t [&>*+*]:border-bl-soft">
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
                    <span className="text-[13px] text-bl-ink2">{t(metaKey(g.type))}</span>
                  </span>
                  <RadioDot on={on} />
                </button>
              );
            })}
          </div>
        </Section>

        {allowedModes.length > 1 ? (
          <Section label={t('games.create.withWhom')}>
            <Segmented<GameMode>
              label={t('games.create.mode')}
              value={mode}
              onChange={setModeChoice}
              options={allowedModes.map((m) => {
                const key = MODE_LABEL[gameType][m];
                return { id: m, label: key ? t(key) : m };
              })}
            />
          </Section>
        ) : null}

        <Section label={t('nav.subjects')}>
          {subjects.isLoading ? <LoadingBlock rows={2} /> : null}
          {subjects.isError ? <ErrorNote error={subjects.error} onRetry={() => subjects.refetch()} /> : null}
          {subjects.data && !subjects.data.length ? (
            <Banner tone="info">{t('games.create.noSubjects')}</Banner>
          ) : null}
          {subjects.data?.length ? (
            <>
              <label htmlFor="game-subject" className="sr-only">
                {t('exam.subject')}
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
                {t('exam.topic')}
              </label>
              <TextInput
                id="game-topic"
                className="h-12 text-[15px]"
                placeholder={t('exam.topicPlaceholder')}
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

        {subject && availability !== null ? (
          <p className="m-0 text-sm leading-[1.4] text-bl-ink2" aria-live="polite">
            {availability}
          </p>
        ) : null}
        {generating ? (
          <Banner tone="info">{t('games.create.genBanner')}</Banner>
        ) : null}

        {gameType === 'conquest' ? (
          <section className="flex flex-col gap-3.5 rounded-2xl border border-bl-line bg-white p-4">
            <div className="flex flex-col gap-2">
              <span className="text-[13px] text-bl-ink2">{t('games.create.map')}</span>
              <Segmented
                label={t('games.create.mapSize')}
                size="sm"
                value={String(size)}
                onChange={(id) => setSize(Number(id))}
                options={[5, 6, 7].map((n) => ({ id: String(n), label: `${n} × ${n}` }))}
              />
            </div>
            <div className="flex flex-col gap-2">
              <span className="text-[13px] text-bl-ink2">{t('games.create.answerTimeSec')}</span>
              {seg([20, 30, 45, 60], answerS, setAnswerS, t('games.create.answerTime'))}
            </div>
          </section>
        ) : null}
        {gameType === 'checkers' || gameType === 'battleship' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">{t('games.create.answerTimeSec')}</span>
            {seg([20, 30, 45, 60], answerS, setAnswerS, t('games.create.answerTime'))}
          </section>
        ) : null}
        {gameType === 'baige' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">{t('games.create.stagesHint')}</span>
            {seg([3, 4, 5, 6, 7], stages, setStages, t('games.create.stages'))}
          </section>
        ) : null}
        {gameType === 'auction' || gameType === 'fact_check' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">{t('games.create.rounds')}</span>
            {seg([5, 8, 10, 12], rounds, setRounds, t('games.create.rounds'))}
          </section>
        ) : null}
        {gameType === 'escape_room' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">{t('games.create.escapeTime')}</span>
            {seg([5, 10, 15], minutes, setMinutes, t('games.time'))}
          </section>
        ) : null}
        {gameType === 'tower_defense' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">{t('games.create.wavesHint')}</span>
            {seg([5, 6], waves, setWaves, t('games.create.waves'))}
          </section>
        ) : null}
        {gameType === 'spyfall' ? (
          <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
            <span className="text-[13px] text-bl-ink2">{t('games.create.talkMin')}</span>
            {seg([3, 4, 5, 6], talk, setTalk, t('games.create.talk'))}
          </section>
        ) : null}

        <p className="m-0 text-[13px] leading-[1.45] text-bl-ink2">{t(noteKey(gameType))}</p>
        {error ? <Banner tone="bad">{error}</Banner> : null}
      </div>
    </BareScreen>
  );
}
