// Емтихан · деңгей таңдау (дизайн: Main.dc.html, ExamStates.dc.html «Аяқталмаған»; D93).
// Емтихан — пән бойынша жалпы тестілеу: пән мен тақырып /exam/picker бетінде (тақырыпты оқушы не мұғалім жазады),
// деңгейдің кез келгені ашық. Банкте сұрақ жетпесе, деңгей басталғанда тапсырмалар осы тақырыпқа құрылады.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import AppShell from '@/components/bl/AppShell';
import { ChevronDownIcon, LessonsIcon } from '@/components/bl/icons';
import { Badge, Banner, Button, ButtonLink, Card, ConfirmSheet, ErrorNote, LoadingBlock, Page } from '@/components/bl/ui';
import MixedTestPanel from '@/components/exam/MixedTestPanel';
import { type ExamMode, useExamSelection } from '@/lib/exam-selection';
import { ExaminerApiError, LEVEL_TITLES, localizeFormatTitle, type LevelCard, useExaminerApi } from '@/lib/examiner-api';
import { cn } from '@/lib/utils';
import { tr, useT, type MessageKey } from '@/i18n';

const MODES: { id: ExamMode; label: MessageKey }[] = [
  { id: 'levels', label: 'exam.mode.levels' },
  { id: 'mixed', label: 'exam.mixed.title' },
];

/** D97: 4 деңгейлік емтихан мен пән бойынша аралас тесттің арасында таңдау. */
function ModeSwitch({ mode, onChange }: { mode: ExamMode; onChange: (mode: ExamMode) => void }) {
  const { t } = useT();
  return (
    <div role="radiogroup" aria-label={t('exam.modeAria')} className="grid grid-cols-2 gap-1 rounded-2xl border border-bl-line bg-white p-1 lg:max-w-[420px]">
      {MODES.map((m) => {
        const on = m.id === mode;
        return (
          <button
            key={m.id}
            type="button"
            role="radio"
            aria-checked={on}
            onClick={() => onChange(m.id)}
            className={cn(
              'min-h-11 rounded-xl border-0 px-3 text-[15px] font-semibold transition-colors',
              on ? 'bg-bl-ink text-white' : 'bg-white text-bl-ink2 hover:text-bl-ink',
            )}
          >
            {t(m.label)}
          </button>
        );
      })}
    </div>
  );
}

function levelStatus(card: LevelCard): { text: string; tone: 'good' | 'neutral' } {
  const p = card.last.p;
  if (p === null) return { text: tr('exam.notTakenCap'), tone: 'neutral' };
  const value = `${Math.round(p)}%`;
  return card.last.mastered ? { text: tr('exam.masteredWith', { value }), tone: 'good' } : { text: value, tone: 'neutral' };
}

export default function ExamHomePage() {
  const { t } = useT();
  const api = useExaminerApi();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [sel, update] = useExamSelection();
  const mixedMode = sel.mode === 'mixed';
  const [startError, setStartError] = useState<string | null>(null);
  const [confirmAbandon, setConfirmAbandon] = useState(false);

  const subjects = useQuery({ queryKey: ['examiner', 'subjects'], queryFn: api.subjects });
  const subject = subjects.data?.find((s) => s.subject_id === sel.subjectId) ?? null;
  // D102: тақырып міндетті емес — бос болса, бүкіл пән.
  const chosen = Boolean(subject);
  const scopeLabel = subject ? `${subject.title} · ${sel.topic.trim() || t('exam.wholeSubject')}` : '';

  const levels = useQuery({
    queryKey: ['examiner', 'subject-levels', subject?.subject_id],
    queryFn: () => api.subjectLevels(subject?.subject_id as string),
    enabled: chosen && !mixedMode,
  });
  const active = useQuery({ queryKey: ['examiner', 'active'], queryFn: api.active });

  const start = useMutation({
    mutationFn: (level: number) => api.startByTopic(subject?.subject_id as string, sel.topic, level),
    onSuccess: (session) => navigate(`/exam/session/${session.session_id}`),
    onError: (error) => {
      if (error instanceof ExaminerApiError && error.code === 'ACTIVE_SESSION_EXISTS') {
        const id = error.details.session_id;
        if (typeof id === 'string') {
          navigate(`/exam/session/${id}`);
          return;
        }
      }
      setStartError(error instanceof Error ? error.message : t('exam.err.start'));
    },
  });

  const abandon = useMutation({
    mutationFn: (sessionId: string) => api.abandon(sessionId),
    onSuccess: async () => {
      setConfirmAbandon(false);
      await queryClient.invalidateQueries({ queryKey: ['examiner'] });
    },
  });

  const preparing = active.data?.status === 'preparing';

  return (
    <AppShell>
      <Page className="gap-[22px] pt-6">
        <div className="flex flex-col gap-[22px] lg:flex-row lg:flex-wrap lg:items-end lg:justify-between lg:gap-6">
          <div className="flex min-w-0 flex-col gap-1">
            <h1 className="m-0 text-[28px] font-bold leading-[1.15] tracking-[-0.02em]">{t('nav.exam')}</h1>
            {mixedMode ? (
              <p className="m-0 flex min-h-8 items-center text-[15px] text-bl-ink2">{t('exam.mixed.sub')}</p>
            ) : (
              <Link
                to="/exam/picker"
                aria-label={chosen ? t('exam.changeScope', { scope: scopeLabel }) : t('exam.pickScope')}
                className="flex min-h-8 min-w-0 items-center gap-1 self-start text-[15px] text-bl-ink2 no-underline"
              >
                <span className="truncate">{chosen ? scopeLabel : t('exam.pickScopeShort')}</span>
                <ChevronDownIcon size={16} />
              </Link>
            )}
          </div>

          <div className="lg:order-last lg:basis-full">
            <ModeSwitch mode={sel.mode} onChange={(mode) => update({ mode })} />
          </div>

          {active.data ? (
            <Card className="flex flex-col gap-3 p-4 lg:order-last lg:basis-full">
              <div className="flex items-center gap-3.5">
                <span aria-hidden="true" className="flex h-11 w-11 flex-none items-center justify-center rounded-xl bg-bl-ink text-lg font-bold text-white">
                  {active.data.mode === 'mixed' ? active.data.progress.total : active.data.level}
                </span>
                <span className="flex min-w-0 flex-col gap-0.5">
                  <span className="text-[17px] font-semibold">{preparing ? t('exam.preparing') : t('exam.unfinished')}</span>
                  <span className="truncate text-sm text-bl-ink2">{active.data.scope.title}</span>
                </span>
              </div>
              {preparing ? null : (
                <div className="flex flex-col gap-1.5">
                  <div className="flex justify-between text-[13px] text-bl-ink2">
                    <span>{t('exam.doneCount')}</span>
                    <span className="font-semibold text-bl-ink">
                      {active.data.progress.answered} / {active.data.progress.total}
                    </span>
                  </div>
                  <div aria-hidden="true" className="h-1.5 overflow-hidden rounded-full bg-bl-line">
                    <div
                      className="h-full rounded-full bg-bl-ink"
                      style={{ width: `${active.data.progress.total ? (active.data.progress.answered / active.data.progress.total) * 100 : 0}%` }}
                    />
                  </div>
                </div>
              )}
              <ButtonLink to={`/exam/session/${active.data.session_id}`}>{preparing ? t('exam.open') : t('auth.continue')}</ButtonLink>
              <Button variant="secondary" size="md" onClick={() => setConfirmAbandon(true)}>
                {preparing ? t('exam.stop') : t('exam.finishAndNew')}
              </Button>
            </Card>
          ) : null}

          {subjects.isError ? (
            <div className="lg:order-last lg:basis-full">
              <ErrorNote error={subjects.error} onRetry={() => subjects.refetch()} />
            </div>
          ) : null}
        </div>

        {mixedMode ? (
          <section className="flex flex-col gap-2.5 lg:max-w-[560px]">
            <div className="flex flex-col gap-0.5">
              <h2 className="m-0 text-xl font-bold tracking-[-0.01em]">{t('exam.mixed.title')}</h2>
              <p className="m-0 text-sm text-bl-ink2">{t('exam.mixed.hint')}</p>
            </div>
            <MixedTestPanel />
          </section>
        ) : chosen ? (
          <section className="flex flex-col gap-2.5">
            <div className="flex flex-col gap-0.5">
              <h2 className="m-0 text-xl font-bold tracking-[-0.01em]">{t('exam.chooseLevel')}</h2>
              <p className="m-0 text-sm text-bl-ink2">{t('exam.anyLevel')}</p>
            </div>
            {startError ? <Banner tone="warn">{startError}</Banner> : null}
            {levels.isLoading ? <LoadingBlock rows={4} /> : null}
            {levels.isError ? <ErrorNote error={levels.error} onRetry={() => levels.refetch()} /> : null}

            <div className="flex flex-col gap-2.5 lg:grid lg:grid-cols-[repeat(auto-fit,minmax(300px,1fr))] lg:gap-4">
              {levels.data?.levels.map((card) => {
                const status = levelStatus(card);
                return (
                  <button
                    key={card.level}
                    type="button"
                    disabled={start.isPending}
                    onClick={() => {
                      setStartError(null);
                      start.mutate(card.level);
                    }}
                    className="flex items-start gap-3.5 rounded-2xl border border-bl-line bg-white p-4 text-left text-bl-ink transition-colors hover:border-bl-field disabled:cursor-default disabled:opacity-60 disabled:hover:border-bl-line"
                  >
                    <span aria-hidden="true" className="flex h-11 w-11 flex-none items-center justify-center rounded-xl bg-bl-ink text-lg font-bold text-white">
                      {card.level}
                    </span>
                    <span className="flex min-w-0 flex-1 flex-col gap-1.5">
                      <span className="flex items-center justify-between gap-2">
                        <span className="text-[17px] font-semibold">{LEVEL_TITLES[card.level] ?? card.title}</span>
                        <Badge tone={status.tone}>{status.text}</Badge>
                      </span>
                      <span className="text-sm leading-[1.4] text-bl-ink2">{card.formats.map(localizeFormatTitle).join(', ')}</span>
                      <span className="text-[13px] text-bl-ink2">
                        {t('exam.cardMeta', { tasks: card.tasks, minutes: card.minutes })}
                      </span>
                    </span>
                  </button>
                );
              })}
            </div>
          </section>
        ) : subjects.isLoading ? (
          <LoadingBlock rows={3} />
        ) : (
          <section className="flex flex-col items-center gap-3 rounded-[20px] border border-bl-line bg-white px-5 py-7 text-center">
            <span aria-hidden="true" className="flex h-14 w-14 items-center justify-center rounded-full bg-bl-soft">
              <LessonsIcon size={26} />
            </span>
            <h2 className="m-0 text-[22px] font-bold">{t('exam.whatOn')}</h2>
            <p className="m-0 text-[15px] leading-normal text-bl-ink3">{t('exam.whatOnText')}</p>
            <ButtonLink to="/exam/picker" full={false} className="px-6">
              {t('exam.pickScope')}
            </ButtonLink>
          </section>
        )}
      </Page>

      <ConfirmSheet
        open={confirmAbandon}
        onClose={() => setConfirmAbandon(false)}
        title={preparing ? t('exam.stopPrepTitle') : t('exam.finishTitle')}
        description={preparing ? t('exam.stopPrepText') : t('exam.abandonText')}
        cancelLabel={preparing ? t('exam.wait') : t('auth.continue')}
        confirmLabel={preparing ? t('exam.stop') : t('exam.finish')}
        busy={abandon.isPending}
        onConfirm={() => active.data && abandon.mutate(active.data.session_id)}
      />
    </AppShell>
  );
}
