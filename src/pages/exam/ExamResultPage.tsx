// Сессия нәтижесі (дизайн: Result.dc.html; api §3.7). X3 деңгей балына кірмейді (bagalau §4.2).
import { useQuery } from '@tanstack/react-query';
import { Link, useParams } from 'react-router-dom';

import {
  Banner,
  Card,
  CheckIcon,
  ExamScreen,
  LoadingBlock,
  PrimaryLink,
  SecondaryLink,
  SectionLabel,
  SimpleHeader,
} from '@/components/exam/ExamUi';
import { LevelGrid } from '@/components/exam/LevelGrid';
import { useT } from '@/i18n';
import { FORMAT_TITLES, LEVEL_TITLES, mixSummary, useExaminerApi } from '@/lib/examiner-api';

function LockIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="5" y="11" width="14" height="10" rx="2" />
      <path d="M8 11V8a4 4 0 0 1 8 0v3" />
    </svg>
  );
}

export default function ExamResultPage() {
  const { t } = useT();
  const { sessionId = '' } = useParams();
  const api = useExaminerApi();

  const result = useQuery({
    queryKey: ['examiner', 'result', sessionId],
    queryFn: () => api.result(sessionId),
    enabled: Boolean(sessionId),
    retry: false,
  });

  const footer = (
    <>
      <PrimaryLink to="/exam">{t('exam.result.otherLevel')}</PrimaryLink>
      <SecondaryLink to="/exam/profile">{t('exam.result.toProfile')}</SecondaryLink>
    </>
  );

  if (result.isError) {
    return (
      <ExamScreen header={<SimpleHeader title={t('exam.result.title')} to="/exam" />} footer={footer}>
        <Banner tone="bad">{(result.error as Error).message}</Banner>
      </ExamScreen>
    );
  }
  const data = result.data;
  if (!data) {
    return (
      <ExamScreen header={<SimpleHeader title={t('exam.result.title')} to="/exam" />}>
        <LoadingBlock />
      </ExamScreen>
    );
  }

  const x3Title =
    data.x3.status === 'passed'
      ? t('exam.boss.won')
      : data.x3.status === 'failed'
        ? t('exam.boss.lost')
        : t('exam.boss.locked');

  // D97: «Пән бойынша тест» — жаттығу. Меңгеру шегі, деңгей боссы мен профиль тек деңгейлік емтиханда.
  const mixed = data.mode === 'mixed';

  return (
    <ExamScreen header={<SimpleHeader title={t('exam.result.title')} to="/exam" />} footer={footer}>
      <p className="m-0 text-sm text-[#5E5E5E]">
        {mixed ? t('exam.mixed.title') : `${data.level} · ${LEVEL_TITLES[data.level]}`} — {data.scope.title}
      </p>
      <Card className="flex flex-col items-center gap-2 rounded-[20px] px-4 py-6">
        <span className="text-[56px] font-bold leading-none tracking-[-0.03em]">{Math.round(data.p)}%</span>
        {mixed ? (
          <span className="text-[13px] text-[#5E5E5E]">
            {data.mix ? mixSummary(data.mix) : t('exam.tasks', { n: data.total.max / 4 })}
          </span>
        ) : data.mastered ? (
          <span className="flex items-center gap-1.5 rounded-full bg-[#E6F3EA] px-3 py-1.5 text-sm font-semibold text-[#1F6B3F]">
            <CheckIcon size={16} /> {t('exam.mastered')}
          </span>
        ) : (
          // D107: межеден өткен бірінші сессия «меңгерілмеді» емес — растауды күтеді (сол белгі, басқа мәтін).
          <span className="rounded-full bg-[#ECE9E3] px-3 py-1.5 text-sm font-semibold text-[#4A4A4A]">
            {data.p >= data.threshold ? t('exam.passedPending') : t('exam.notMastered')}
          </span>
        )}
        {mixed ? null : <span className="text-[13px] text-[#5E5E5E]">{t('exam.thresholdIs', { p: data.threshold })}</span>}
        {!mixed && data.p_low != null && data.p_high != null ? (
          <span className="text-[13px] text-[#5E5E5E]">
            {t('exam.result.interval', { low: Math.round(data.p_low), high: Math.round(data.p_high) })}
          </span>
        ) : null}
        {!mixed && !data.mastered && data.p >= data.threshold ? (
          <span className="max-w-[320px] text-center text-[13px] text-[#5E5E5E]">{t('exam.result.confirmNext')}</span>
        ) : null}
      </Card>

      <Card className="flex flex-col">
        {data.breakdown.map((row) => (
          <div key={`${row.format}-${row.block}`} className="flex items-center justify-between border-b border-[#ECE9E3] px-4 py-3.5">
            <span className="flex flex-col gap-0.5">
              <span className="text-[15px] font-semibold">{FORMAT_TITLES[row.format] ?? row.format}</span>
              <span className="text-[13px] text-[#5E5E5E]">{t('exam.tasks', { n: row.tasks })}</span>
            </span>
            <span className="text-[15px] font-semibold">
              {row.score} / {row.max}
            </span>
          </div>
        ))}
        <div className="flex items-center justify-between px-4 py-3.5">
          <span className="text-[15px] font-bold">{t('exam.total')}</span>
          <span className="text-[15px] font-bold">
            {data.total.score} / {data.total.max}
          </span>
        </div>
      </Card>

      {!data.is_final ? (
        <Banner tone="warn">{t('exam.result.provisional')}</Banner>
      ) : null}
      {data.items?.some((item) => item.appealable && !item.appealed) ? (
        <Link
          to={`/exam/result/${sessionId}/appeal`}
          className="flex min-h-11 items-center self-start text-sm font-semibold text-[#111111] underline underline-offset-2"
        >
          {t('exam.result.disagree')}
        </Link>
      ) : null}
      {data.items?.some((item) => item.appealed) ? (
        <Banner tone="info">{t('exam.result.appealQueued')}</Banner>
      ) : null}

      {/* D107: деңгейлік емтиханда қате жауаптың түсіндірмесі сессия кезінде емес, осы жерде ашылады. */}
      {data.items?.some((item) => item.explanation) ? (
        <section className="flex flex-col gap-2">
          <SectionLabel>{t('exam.result.explanations')}</SectionLabel>
          <Card className="flex flex-col">
            {data.items
              .filter((item) => item.explanation)
              .map((item) => (
                <div key={item.item_id} className="flex flex-col gap-1 border-b border-[#ECE9E3] px-4 py-3.5 last:border-b-0">
                  <span className="text-[13px] font-semibold text-[#5E5E5E]">
                    {t('exam.result.taskNo', { n: item.position })} · {FORMAT_TITLES[item.format] ?? item.format}
                  </span>
                  <p className="m-0 text-[15px] leading-[1.45]">{item.explanation}</p>
                </div>
              ))}
          </Card>
        </section>
      ) : null}

      {data.level === 3 && data.part_d != null && data.part_a != null ? (
        <Card className="grid grid-cols-2 gap-3 px-4 py-3.5">
          <div className="flex flex-col gap-0.5">
            <span className="text-xs font-semibold text-[#5E5E5E]">{t('exam.result.dialogBlock')}</span>
            <span className="text-lg font-bold">{Math.round(data.part_d * 100)}%</span>
          </div>
          <div className="flex flex-col gap-0.5">
            <span className="text-xs font-semibold text-[#5E5E5E]">{t('exam.result.codeBlock')}</span>
            <span className="text-lg font-bold">{Math.round(data.part_a * 100)}%</span>
          </div>
        </Card>
      ) : null}


      {mixed ? null : (
        <Card className="flex flex-col gap-1.5 px-4 py-3.5">
          <span className="flex items-center gap-2 text-[15px] font-semibold">
            {data.x3.status === 'passed' ? <CheckIcon /> : <LockIcon />}
            {x3Title}
          </span>
          <p className="m-0 text-sm leading-snug text-[#5E5E5E]">
            {data.x3.reason ??
              (data.x3.status === 'passed'
                ? t('exam.boss.solved')
                : t('exam.boss.note'))}
          </p>
        </Card>
      )}

      {mixed ? (
        <p className="m-0 text-[13px] leading-snug text-[#5E5E5E]">
          {t('exam.result.mixedNote')}
        </p>
      ) : data.scope.type === 'subject' ? (
        <section className="flex flex-col gap-2.5">
          <SectionLabel>{t('exam.result.profileOf', { subject: data.subject_profile.subject.title })}</SectionLabel>
          <LevelGrid levels={data.subject_profile.levels} />
          <p className="m-0 text-[13px] leading-snug text-[#5E5E5E]">
            {t('exam.result.totalPending')}
          </p>
        </section>
      ) : (
        <p className="m-0 text-[13px] leading-snug text-[#5E5E5E]">
          {t('exam.result.scopeNote')}
        </p>
      )}
    </ExamScreen>
  );
}
