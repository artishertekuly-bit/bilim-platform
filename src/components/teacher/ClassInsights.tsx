// D107: сынып аналитикасы дәлелдер журналынан — тақырыптардың жылу картасы, қате түсінік кластерлері және ең жиі
// таңдалған қате нұсқалар (`/teacher/classes/{id}/heatmap|misconceptions|distractors`). Тек мұғалімге: бэкенд
// `require_teacher_id` (403), маршрут TEACHER_ROLES, мұнда да рөл тексеріледі. Стиль — ClassAnalytics-тегі bl-токендер.
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';

import { Badge, EmptyNote, ErrorNote, LoadingBlock, Segmented } from '@/components/bl/ui';
import { intlLocale, useT, type MessageKey } from '@/i18n';
import { useAuth } from '@/lib/auth-context';
import {
  useExaminerApi,
  type ClassBook,
  type DistractorRow,
  type MisconceptionCluster,
  type TopicHeatRow,
} from '@/lib/examiner-api';
import { cn } from '@/lib/utils';

type View = 'heatmap' | 'misconceptions' | 'distractors';

const ERROR_LABELS: Record<string, MessageKey> = {
  MISC: 'teacher.in.err.MISC',
  GAP: 'teacher.in.err.GAP',
  EXAM_WRONG: 'teacher.in.err.EXAM_WRONG',
  GAME_WRONG: 'teacher.in.err.GAME_WRONG',
};

/** `kazakh6.md#§10` → { book: 'kazakh6.md', section: '10' }. */
function splitNode(nodeId: string): { book: string; section: string | null } {
  const at = nodeId.indexOf('#');
  if (at < 0) return { book: nodeId, section: null };
  return { book: nodeId.slice(0, at), section: nodeId.slice(at + 1).replace(/^§/, '') || null };
}

/** Correct-share band: < 50 % weak, < 75 % shaky, otherwise solid (the same cut-offs as the exam's P colours). */
function band(rate: number | null): 'bad' | 'warn' | 'ok' | 'none' {
  if (rate === null) return 'none';
  if (rate < 0.5) return 'bad';
  if (rate < 0.75) return 'warn';
  return 'ok';
}

function useTopicLabel(books: ClassBook[]) {
  const { t } = useT();
  const titles = new Map(books.map((b) => [b.book, b.title]));
  return (nodeId: string | null): { title: string; section: string | null } => {
    if (!nodeId) return { title: '—', section: null };
    const { book, section } = splitNode(nodeId);
    return {
      title: titles.get(book) ?? book.replace(/\.md$/, ''),
      section: section ? t('teacher.in.section', { n: section }) : null,
    };
  };
}

function TopicName({ title, section }: { title: string; section: string | null }) {
  return (
    <span className="flex min-w-0 items-baseline gap-1.5">
      {section ? <span className="flex-none text-[15px] font-bold tabular-nums">{section}</span> : null}
      <span className="truncate text-sm text-bl-ink2">{title}</span>
    </span>
  );
}

function InsightsEmpty() {
  const { t } = useT();
  return (
    <div className="rounded-[14px] border border-dashed border-bl-dash bg-bl-bg px-4 py-5 text-center">
      <p className="m-0 text-[15px] font-semibold text-bl-ink">{t('teacher.in.empty')}</p>
      <p className="m-0 mt-1 text-sm leading-[1.45] text-bl-ink2">{t('teacher.in.emptyText')}</p>
    </div>
  );
}

function Note({ children }: { children: string }) {
  return <p className="m-0 mt-1 text-[13px] leading-[1.45] text-bl-ink2">{children}</p>;
}

function HeatRow({ row, label }: { row: TopicHeatRow; label: { title: string; section: string | null } }) {
  const { t } = useT();
  const tone = band(row.correct_rate);
  const pct = row.correct_rate === null ? null : Math.round(row.correct_rate * 100);
  return (
    <li className="flex flex-col gap-2 rounded-[14px] border border-bl-line bg-white px-3.5 py-3">
      <div className="flex items-center justify-between gap-3">
        <TopicName {...label} />
        <span
          className={cn(
            'flex-none rounded-full px-2.5 py-1 text-xs font-bold tabular-nums',
            tone === 'bad' && 'bg-bl-badbg text-bl-badtext',
            tone === 'warn' && 'bg-bl-warnbg text-bl-warntext',
            tone === 'ok' && 'bg-bl-okbg text-bl-oktext',
            tone === 'none' && 'bg-bl-soft text-bl-ink3',
          )}
        >
          {pct === null ? t('teacher.in.noRate') : t('teacher.in.correct', { p: pct })}
        </span>
      </div>
      <div
        className="h-2 overflow-hidden rounded-full bg-bl-soft"
        role="meter"
        aria-label={label.section ? `${label.section} ${label.title}` : label.title}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct ?? undefined}
      >
        <div
          className={cn(
            'h-full rounded-full',
            tone === 'bad' && 'bg-bl-danger',
            tone === 'warn' && 'bg-[#C98A1B]',
            tone === 'ok' && 'bg-bl-ok',
          )}
          style={{ width: `${pct ?? 0}%` }}
        />
      </div>
      <span className="text-[13px] text-bl-ink2 tabular-nums">
        {t('teacher.in.topicMeta', { students: row.students, failures: row.failures, events: row.events })}
      </span>
    </li>
  );
}

function ClusterRow({ row, label }: { row: MisconceptionCluster; label: { title: string; section: string | null } }) {
  const { t, locale } = useT();
  const kind = ERROR_LABELS[row.error_type ?? ''] ?? 'teacher.in.err.other';
  const date = row.last_at
    ? new Intl.DateTimeFormat(intlLocale(locale), { day: 'numeric', month: 'short' }).format(new Date(row.last_at))
    : null;
  return (
    <li className="flex flex-col gap-2 rounded-[14px] border border-bl-line bg-white px-3.5 py-3">
      <div className="flex items-center justify-between gap-3">
        <TopicName {...label} />
        <Badge tone={row.error_type === 'MISC' || row.error_type === 'EXAM_WRONG' ? 'warn' : 'muted'}>{t(kind)}</Badge>
      </div>
      <span className="text-[13px] text-bl-ink2 tabular-nums">
        {t('teacher.in.clusterMeta', { students: row.students, events: row.events })}
        {date ? ` · ${t('teacher.in.lastAt', { date })}` : ''}
      </span>
      {row.examples.length ? (
        <div className="flex flex-col gap-1">
          <span className="text-xs font-semibold text-bl-ink3">{t('teacher.in.examples')}</span>
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {row.examples.map((ex, i) => (
              <li key={i} className="rounded-[10px] bg-bl-bg px-3 py-2 text-sm leading-[1.4] text-bl-ink">
                {ex}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </li>
  );
}

function DistractorItem({ row, label }: { row: DistractorRow; label: { title: string; section: string | null } }) {
  const { t } = useT();
  return (
    <li className="flex flex-col gap-2 rounded-[14px] border border-bl-line bg-white px-3.5 py-3">
      <TopicName {...label} />
      <p className="m-0 text-[15px] font-semibold leading-[1.4] text-bl-ink">{row.stem}</p>
      <div className="flex items-start gap-2 rounded-[10px] bg-bl-badbg px-3 py-2">
        <span className="flex-none text-xs font-bold uppercase text-bl-badtext">{t('teacher.in.wrongOption')}</span>
        <span className="text-sm leading-[1.4] text-bl-badtext">{row.option_text || row.option_id}</span>
      </div>
      <span className="text-[13px] text-bl-ink2 tabular-nums">
        {t('teacher.in.picks', { picks: row.picks, students: row.students })}
      </span>
    </li>
  );
}

export default function ClassInsights({ classId, books }: { classId: string; books: ClassBook[] }) {
  const { t } = useT();
  const { user } = useAuth();
  const api = useExaminerApi();
  const [view, setView] = useState<View>('heatmap');
  const isTeacher = user?.role === 'teacher';
  const label = useTopicLabel(books);

  const heatmap = useQuery({
    queryKey: ['examiner', 'teacher', 'class-heatmap', classId],
    queryFn: () => api.teacherClassHeatmap(classId),
    enabled: isTeacher && view === 'heatmap',
  });
  const misconceptions = useQuery({
    queryKey: ['examiner', 'teacher', 'class-misconceptions', classId],
    queryFn: () => api.teacherClassMisconceptions(classId),
    enabled: isTeacher && view === 'misconceptions',
  });
  const distractors = useQuery({
    queryKey: ['examiner', 'teacher', 'class-distractors', classId],
    queryFn: () => api.teacherClassDistractors(classId),
    enabled: isTeacher && view === 'distractors',
  });

  if (!isTeacher) return <EmptyNote>{t('system.forbidden.title')}</EmptyNote>;

  const current = view === 'heatmap' ? heatmap : view === 'misconceptions' ? misconceptions : distractors;
  const days = heatmap.data?.days ?? misconceptions.data?.days;

  return (
    <div className="flex flex-col gap-3">
      <Segmented<View>
        label={t('teacher.in.view')}
        size="sm"
        value={view}
        onChange={setView}
        options={[
          { id: 'heatmap', label: t('teacher.in.heatmap') },
          { id: 'misconceptions', label: t('teacher.in.misconceptions') },
          { id: 'distractors', label: t('teacher.in.distractors') },
        ]}
      />
      {view !== 'distractors' && days ? (
        <span className="text-[13px] font-semibold text-bl-ink3">{t('teacher.in.window', { days })}</span>
      ) : null}

      {current.isLoading ? <LoadingBlock rows={4} /> : null}
      {current.isError ? <ErrorNote error={current.error} onRetry={() => current.refetch()} /> : null}

      {view === 'heatmap' && heatmap.data ? (
        heatmap.data.topics.length ? (
          <>
            <ul className="m-0 flex list-none flex-col gap-2 p-0">
              {heatmap.data.topics.map((row) => (
                <HeatRow key={`${row.node_id}|${row.textbook_id ?? ''}`} row={row} label={label(row.node_id)} />
              ))}
            </ul>
            <Note>{t('teacher.in.heatLegend')}</Note>
          </>
        ) : (
          <InsightsEmpty />
        )
      ) : null}

      {view === 'misconceptions' && misconceptions.data ? (
        misconceptions.data.clusters.length ? (
          <ul className="m-0 flex list-none flex-col gap-2 p-0">
            {misconceptions.data.clusters.map((row) => (
              <ClusterRow key={`${row.node_id}|${row.error_type ?? ''}`} row={row} label={label(row.node_id)} />
            ))}
          </ul>
        ) : (
          <InsightsEmpty />
        )
      ) : null}

      {view === 'distractors' && distractors.data ? (
        distractors.data.distractors.length ? (
          <>
            <ul className="m-0 flex list-none flex-col gap-2 p-0">
              {distractors.data.distractors.map((row) => (
                <DistractorItem key={`${row.question_id}|${row.option_id}`} row={row} label={label(row.node_id)} />
              ))}
            </ul>
            <Note>{t('teacher.in.distractorLegend')}</Note>
          </>
        ) : (
          <InsightsEmpty />
        )
      ) : null}
    </div>
  );
}
