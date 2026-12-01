// Сынып нәтижесі (дизайн: TeacherClass.dc.html; karta §4.2, D38): профильдер кестесі және рейтинг.
// Код, QR және оқушыны шығару — «Сыныптар мен кодтар» бетінде (/teacher/classes).
import { useQuery } from '@tanstack/react-query';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';

import { ButtonLink, ErrorNote, LoadingBlock, StateCard } from '@/components/bl/ui';
import ClassAnalytics from '@/components/teacher/ClassAnalytics';
import TeacherScreen from '@/components/teacher/TeacherScreen';
import { useT } from '@/i18n';
import { classKeys, classRoster, teacherClasses } from '@/lib/classes-api';

export default function TeacherClassPage() {
  const { t } = useT();
  const { classId = '' } = useParams();
  const classes = useQuery({ queryKey: classKeys.teacherClasses, queryFn: teacherClasses });
  const roster = useQuery({ queryKey: classKeys.roster(classId), queryFn: () => classRoster(classId), enabled: !!classId });
  const current = classes.data?.find((c) => c.class_id === classId);
  const names = useMemo(() => new Map((roster.data ?? []).map((s) => [s.student_id, s.full_name])), [roster.data]);

  return (
    <TeacherScreen
      title={current ? `${current.title} · ${current.subject}` : t('teacher.class')}
      back="/teacher"
      backLabel={t('games.host.backPanel')}
      right={
        current ? (
          <ButtonLink to={`/teacher/classes?open=${current.class_id}`} variant="ghost" size="sm" full={false}>
            {t('auth.code')}
          </ButtonLink>
        ) : undefined
      }
    >
      {classes.isLoading ? <LoadingBlock rows={4} /> : null}
      {classes.isError ? <ErrorNote error={classes.error} onRetry={() => classes.refetch()} /> : null}
      {classes.data && !current ? (
        <StateCard mark="404" title={t('teacher.classNotFound')} text={t('teacher.classNotFoundText')}>
          <ButtonLink to="/teacher">{t('games.host.backPanel')}</ButtonLink>
        </StateCard>
      ) : null}
      {current ? <ClassAnalytics classId={classId} names={names} studentLink={(id) => `/teacher/students/${id}`} /> : null}
    </TeacherScreen>
  );
}
