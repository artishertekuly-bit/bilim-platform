// Сабақ редакторы (дизайн: TeacherLessonEditor.dc.html; D20, api §5.1): жариялау шартын дерекқор да тексереді —
// атауы ≥ 5, мәтіні ≥ 20 таңба. Сабақта тест, балл және прогресс жоқ.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import { Badge, Banner, BareScreen, Button, ConfirmSheet, ErrorNote, Field, LoadingBlock, Segmented, StateCard, ButtonLink, TextArea, TextInput, TopBar } from '@/components/bl/ui';
import SafeMarkdown from '@/components/common/SafeMarkdown';
import { useAuth } from '@/lib/auth-context';
import { useT } from '@/i18n';
import { LESSON_STATUS_TITLES, createLesson, deleteLesson, getLesson, platformKeys, updateLesson, type LessonDraft } from '@/lib/platform-api';

const MIN_TITLE = 5;
const MIN_BODY = 20;
const MAX_TITLE = 200;

export default function TeacherLessonEditPage() {
  const { t } = useT();
  const { lessonId } = useParams();
  const isNew = !lessonId;
  const { user } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const lesson = useQuery({ queryKey: platformKeys.lesson(lessonId ?? 'new'), queryFn: () => getLesson(lessonId ?? ''), enabled: !isNew });

  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [media, setMedia] = useState('');
  const [view, setView] = useState<'text' | 'preview'>('text');
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    if (lesson.data) {
      setTitle(lesson.data.title);
      setBody(lesson.data.body_md ?? '');
      setMedia(lesson.data.media_url ?? '');
    }
  }, [lesson.data]);

  const status = lesson.data?.status ?? 'draft';
  const hidden = status === 'hidden';
  const canPublish = title.trim().length >= MIN_TITLE && body.trim().length >= MIN_BODY;
  const mediaValid = !media.trim() || /^https:\/\//i.test(media.trim());

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: platformKeys.teacherLessons });
    void queryClient.invalidateQueries({ queryKey: ['platform', 'lesson'] });
    void queryClient.invalidateQueries({ queryKey: ['platform', 'lessons'] });
  };

  const save = useMutation({
    mutationFn: async (nextStatus: LessonDraft['status'] | null) => {
      const draft: Partial<LessonDraft> = {
        title: title.trim(),
        body_md: body,
        media_url: media.trim() || null,
        ...(nextStatus && !hidden ? { status: nextStatus } : {}),
      };
      if (isNew) return createLesson(user?.id ?? '', { status: 'draft', ...draft } as LessonDraft);
      await updateLesson(lessonId, draft);
      return lessonId;
    },
    onSuccess: (id, nextStatus) => {
      refresh();
      setNotice(
        nextStatus === 'published' ? t('teacher.le.published') : nextStatus === 'draft' ? t('teacher.le.drafted') : t('teacher.le.saved'),
      );
      if (isNew) navigate(`/teacher/lessons/${id}/edit`, { replace: true });
    },
  });
  const remove = useMutation({
    mutationFn: () => deleteLesson(lessonId ?? ''),
    onSuccess: () => {
      refresh();
      navigate('/teacher/lessons', { replace: true });
    },
  });
  const busy = save.isPending || remove.isPending;

  const footer =
    isNew || lesson.data ? (
      status === 'published' ? (
        <>
          <Button onClick={() => save.mutate(null)} disabled={!canPublish || !mediaValid} loading={save.isPending}>
            {t('teacher.le.saveChanges')}
          </Button>
          <Button variant="ghost" size="sm" onClick={() => save.mutate('draft')} disabled={busy}>
            {t('teacher.le.unpublish')}
          </Button>
        </>
      ) : (
        <>
          {!hidden ? (
            <Button onClick={() => save.mutate('published')} disabled={!canPublish || !mediaValid} loading={save.isPending && save.variables === 'published'}>
              {t('teacher.le.publish')}
            </Button>
          ) : null}
          <Button variant={hidden ? 'primary' : 'ghost'} size={hidden ? 'lg' : 'sm'} onClick={() => save.mutate(null)} disabled={busy || !title.trim() || !mediaValid}>
            {save.isPending && save.variables === null ? t('settings.saving') : hidden ? t('settings.save') : t('teacher.le.saveDraft')}
          </Button>
        </>
      )
    ) : null;

  return (
    <BareScreen header={<TopBar back="/teacher/lessons" backLabel={t('lessons.back')} title={isNew ? t('teacher.le.new') : t('teacher.le.edit')} />} footer={footer}>
      <div className="flex flex-col gap-4 px-4 pb-5 pt-2">
        {lesson.isLoading ? <LoadingBlock rows={3} /> : null}
        {lesson.isError ? <ErrorNote error={lesson.error} onRetry={() => lesson.refetch()} /> : null}
        {!isNew && lesson.data === null ? (
          <StateCard mark="404" title={t('lessons.notFound')}>
            <ButtonLink to="/teacher/lessons">{t('lessons.back')}</ButtonLink>
          </StateCard>
        ) : null}

        {isNew || lesson.data ? (
          <>
            {!isNew ? (
              <span className="flex items-center gap-2">
                <Badge tone={status === 'published' ? 'good' : status === 'hidden' ? 'warn' : 'muted'}>{LESSON_STATUS_TITLES[status]}</Badge>
                {status === 'published' ? (
                  <Link to={`/lessons/${lessonId}`} className="text-sm font-semibold text-bl-ink">
                    {t('teacher.le.preview')}
                  </Link>
                ) : null}
              </span>
            ) : null}
            {hidden ? <Banner tone="warn">{t('teacher.le.hidden')}</Banner> : null}

            <div className="flex flex-col gap-2">
              <label htmlFor="lesson-title" className="text-sm font-semibold">
                {t('teacher.le.title')}
              </label>
              <TextInput
                id="lesson-title"
                value={title}
                maxLength={MAX_TITLE}
                placeholder={t('teacher.le.titlePh')}
                onChange={(e) => setTitle(e.target.value)}
              />
              <span className="self-end text-[13px] text-bl-ink2">
                {title.length} / {MAX_TITLE}
              </span>
            </div>

            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between gap-2">
                <label htmlFor="lesson-body" className="text-sm font-semibold">
                  {t('teacher.le.body')}
                </label>
                <div className="w-[200px]">
                  <Segmented<'text' | 'preview'>
                    label={t('teacher.le.view')}
                    size="sm"
                    value={view}
                    onChange={setView}
                    options={[
                      { id: 'text', label: t('teacher.le.text') },
                      { id: 'preview', label: t('teacher.le.previewTab') },
                    ]}
                  />
                </div>
              </div>
              {view === 'preview' ? (
                <div className="min-h-[260px] rounded-[14px] border border-bl-line bg-white px-4 py-3.5 text-base leading-[1.6]">
                  <SafeMarkdown source={body || t('teacher.le.noText')} />
                </div>
              ) : (
                <TextArea
                  id="lesson-body"
                  value={body}
                  maxLength={50000}
                  onChange={(e) => setBody(e.target.value)}
                  placeholder={t('teacher.le.bodyPh')}
                  className="min-h-[260px] resize-y leading-normal"
                />
              )}
              <span className="text-[13px] text-bl-ink2">
                {t('teacher.le.minLen', { minTitle: MIN_TITLE, minBody: MIN_BODY, title: title.trim().length, body: body.trim().length })}
              </span>
            </div>

            <Field label={t('teacher.le.video')} htmlFor="lesson-media" hint={t('teacher.le.videoHint')} error={!mediaValid ? t('teacher.le.videoErr') : undefined}>
              <TextInput
                id="lesson-media"
                type="url"
                inputMode="url"
                value={media}
                maxLength={500}
                placeholder="https://"
                aria-invalid={!mediaValid || undefined}
                onChange={(e) => setMedia(e.target.value)}
              />
            </Field>

            <div className="flex gap-2.5 rounded-[14px] border border-bl-line bg-white px-4 py-3.5">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="mt-px flex-none text-bl-ink3">
                <circle cx="12" cy="12" r="9" />
                <path d="M12 11v5" />
                <path d="M12 7.5v.01" />
              </svg>
              <p className="m-0 text-sm leading-[1.45] text-bl-ink3">{t('teacher.le.note')}</p>
            </div>

            {save.isError || remove.isError ? <ErrorNote error={save.error ?? remove.error} /> : null}
            {notice && !save.isError ? <Banner tone="good">{notice}</Banner> : null}

            {!isNew ? (
              <button
                type="button"
                onClick={() => setConfirmDelete(true)}
                disabled={busy}
                className="h-11 self-start border-0 bg-transparent p-0 text-[15px] font-semibold text-bl-danger disabled:opacity-60"
              >
                {t('teacher.le.delete')}
              </button>
            ) : null}
          </>
        ) : null}
      </div>

      <ConfirmSheet
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        title={t('teacher.le.deleteQ')}
        description={t('teacher.le.deleteText')}
        confirmLabel={t('teacher.le.deleteYes')}
        busy={remove.isPending}
        onConfirm={() => remove.mutate()}
      />
    </BareScreen>
  );
}
