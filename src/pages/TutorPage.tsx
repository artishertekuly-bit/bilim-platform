// AI Tutor (дизайн: Tutor.dc.html, TutorStates.dc.html; api §4, D39, D40, D70, D93).
// Tutor баға қоймайды. Бір диалог барлық пәнге ортақ: тьютор дерекқордағы кез келген пәннен жауап береді,
// дерекқорда жоқ болса, соны айтады. Бұғат — уақытша (cooldown) немесе мұғалім жапқан.
import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';

import AppShell from '@/components/bl/AppShell';
import { SendIcon } from '@/components/bl/icons';
import { Banner, ButtonLink, ErrorNote, LoadingBlock, StateCard } from '@/components/bl/ui';
import { useT } from '@/i18n';
import {
  MAX_TUTOR_MESSAGE_CHARS,
  TutorApiError,
  formatBlockedUntil,
  newRequestId,
  tutorKeys,
  useTutorApi,
  type BlockedReason,
  type TutorMessage,
  type TutorVisual,
} from '@/lib/tutor-api';
import TutorVisualCard from '@/components/bl/TutorVisualCard';
import { readTutorDraft } from '@/modules/simulation-lab/services/tutor-bridge';

interface ChatLine {
  key: string;
  role: 'student' | 'tutor';
  text: string;
  pending?: boolean;
  visuals?: TutorVisual[];
}

interface FailedSend {
  text: string;
  requestId: string;
  message: string;
}

function toLine(message: TutorMessage): ChatLine {
  return { key: message.message_id, role: message.role, text: message.text, visuals: message.visuals };
}

function ClockMark() {
  return (
    <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="13" r="8" />
      <path d="M12 9v4l2.5 2.5" />
    </svg>
  );
}

function LockMark() {
  return (
    <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <rect x="5" y="11" width="14" height="10" rx="2" />
      <path d="M8 11V8a4 4 0 0 1 8 0v3" />
    </svg>
  );
}

export default function TutorPage() {
  const { t } = useT();
  const api = useTutorApi();
  const location = useLocation();
  const navigate = useNavigate();
  const [lines, setLines] = useState<ChatLine[]>([]);
  const [hasMore, setHasMore] = useState(false);
  // Зертхана (D92) дайын хабарды router state арқылы береді: ол тек жолаққа жазылады, оқушы өзі жібереді.
  const [draft, setDraft] = useState(() => readTutorDraft(location.state) ?? '');
  const [sending, setSending] = useState(false);
  const [blocked, setBlocked] = useState<{ reason: BlockedReason; until: string | null } | null>(null);
  const [failed, setFailed] = useState<FailedSend | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // D108 (Tutor.dc.html): соңғы жауаптың астындағы ұсыныс чиптері (SSE `done.suggestions`); жібергенде жасырылады.
  const [chips, setChips] = useState<string[]>([]);
  const abortRef = useRef<AbortController | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  const conversation = useQuery({
    queryKey: tutorKeys.conversation,
    queryFn: api.currentConversation,
    staleTime: Infinity,
  });

  useEffect(() => {
    const data = conversation.data;
    if (!data) return;
    setLines(data.messages.map(toLine));
    setHasMore(data.messages.length >= 30);
    setBlocked(data.blocked_reason ? { reason: data.blocked_reason, until: data.blocked_until } : null);
    setFailed(null);
    setNotice(null);
    setChips([]);
  }, [conversation.data]);

  useEffect(() => () => abortRef.current?.abort(), []);

  // Дайын хабар бір рет қана қойылады: бетті жаңартқанда қайта шықпауы үшін state тазаланады.
  useEffect(() => {
    if (readTutorDraft(location.state)) navigate(`${location.pathname}${location.search}`, { replace: true, state: null });
  }, [location.state, location.pathname, location.search, navigate]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: 'end' });
  }, [lines]);

  // Cooldown біткенде диалог өзі ашылады (D70).
  useEffect(() => {
    if (blocked?.reason !== 'cooldown' || !blocked.until) return;
    const wait = new Date(blocked.until).getTime() - Date.now();
    const timer = window.setTimeout(() => setBlocked(null), Math.max(0, wait) + 1000);
    return () => window.clearTimeout(timer);
  }, [blocked]);

  const conversationId = conversation.data?.conversation_id;

  const loadOlder = useCallback(async () => {
    const first = lines.find((line) => !line.key.startsWith('local-'));
    if (!conversationId || !first) return;
    try {
      const page = await api.messages(conversationId, first.key);
      setLines((current) => [...page.messages.map(toLine), ...current]);
      setHasMore(page.has_more);
    } catch (err) {
      setNotice((err as Error).message);
    }
  }, [api, conversationId, lines]);

  const send = useCallback(
    async (text: string, requestId: string = newRequestId()) => {
      const clean = text.trim();
      if (!conversationId || !clean || sending) return;
      setSending(true);
      setFailed(null);
      setNotice(null);
      setChips([]);
      const tutorKey = `local-tutor-${requestId}`;
      setLines((current) => [
        ...current.filter((line) => line.key !== `local-student-${requestId}` && line.key !== tutorKey),
        { key: `local-student-${requestId}`, role: 'student', text: clean },
        { key: tutorKey, role: 'tutor', text: '', pending: true },
      ]);
      const controller = new AbortController();
      abortRef.current = controller;
      const dropPending = () => setLines((current) => current.filter((line) => line.key !== tutorKey));
      try {
        await api.send(
          conversationId,
          clean,
          {
            onToken: (chunk) =>
              setLines((current) => current.map((line) => (line.key === tutorKey ? { ...line, text: line.text + chunk } : line))),
            onDone: (payload) => {
              setLines((current) =>
                current.map((line) =>
                  line.key === tutorKey ? { ...line, key: payload.message_id, pending: false, visuals: payload.visuals } : line,
                ),
              );
              setChips(payload.suggestions ?? []);
            },
            onBlocked: (payload) => {
              setLines((current) =>
                current.map((line) => (line.key === tutorKey ? { ...line, text: payload.message, pending: false } : line)),
              );
              setBlocked({ reason: payload.blocked_reason, until: payload.blocked_until });
            },
            onError: (error) => {
              dropPending();
              setFailed({ text: clean, requestId, message: error.message });
            },
          },
          requestId,
          controller.signal,
        );
      } catch (err) {
        dropPending();
        const error = err as TutorApiError;
        if (error.code === 'TUTOR_BLOCKED') {
          const reason = (error.details.blocked_reason as BlockedReason | undefined) ?? 'cooldown';
          setBlocked({ reason, until: (error.details.blocked_until as string | null | undefined) ?? null });
          setLines((current) => current.filter((line) => line.key !== `local-student-${requestId}`));
        } else if (error.code === 'RATE_LIMITED') {
          setLines((current) => current.filter((line) => line.key !== `local-student-${requestId}`));
          setNotice(error.message);
          setDraft(clean);
        } else {
          setFailed({ text: clean, requestId, message: error.message });
        }
      } finally {
        setSending(false);
        if (abortRef.current === controller) abortRef.current = null;
      }
    },
    [api, conversationId, sending],
  );

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const text = draft;
    setDraft('');
    void send(text);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      onSubmit(event);
    }
  };

  const loadError = conversation.error as TutorApiError | null;
  // Оқушы осы бетте хабарлама жібергеннен кейін ұсыныс жасырылады (бет қайта ашылғанда жаңартылады).
  const reviewTopics = lines.some((line) => line.key.startsWith('local-student-'))
    ? []
    : (conversation.data?.review_topics ?? []);
  const inputDisabled = !conversationId || sending || !!blocked;

  const header = (
    <header className="flex items-center justify-between gap-3 px-4 pb-2.5 pt-5 lg:mx-auto lg:w-full lg:max-w-[1040px] lg:px-10 lg:pt-8">
      <h1 className="m-0 text-[28px] font-bold leading-[1.15] tracking-[-0.02em]">{t('tutor.title')}</h1>
    </header>
  );

  // TutorStates.dc.html: уақытша жабық және мұғалім жапқан күйлер — диалог орнына.
  if (blocked && !lines.some((l) => l.pending)) {
    return (
      <AppShell>
        {header}
        <div className="mx-auto flex w-full max-w-[480px] flex-col gap-4 px-4 pb-6 pt-4 lg:max-w-[640px]">
          {blocked.reason === 'teacher' ? (
            <StateCard
              mark={<LockMark />}
              markTone="dark"
              title={t('tutor.closedByTeacher')}
              text={t('tutor.closedByTeacherText')}
            >
              <ButtonLink to="/chat">{t('tutor.writeTeacher')}</ButtonLink>
            </StateCard>
          ) : (
            <StateCard
              mark={<ClockMark />}
              markTone="dark"
              title={t('tutor.paused')}
              text={
                <>
                  {t('tutor.pausedText')}
                  {blocked.until ? (
                    <span className="mt-3 block text-[15px] font-bold text-bl-ink">{t('tutor.reopensAt', { time: formatBlockedUntil(blocked.until) })}</span>
                  ) : null}
                </>
              }
            >
              <p className="m-0 text-sm leading-normal text-bl-ink2">{t('tutor.pausedHint')}</p>
              <ButtonLink to="/lessons" variant="secondary" size="md">
                {t('tutor.toLessons')}
              </ButtonLink>
            </StateCard>
          )}
        </div>
      </AppShell>
    );
  }

  return (
    <AppShell fill>
      {header}
      {/* Ноутбукта (дизайн: DesktopStudent.dc.html «Тьютор») диалог ақ картада, оң жақта қысқа панель. */}
      <div className="flex min-h-0 flex-1 flex-col lg:mx-auto lg:w-full lg:max-w-[1040px] lg:flex-row lg:gap-6 lg:px-10 lg:pb-6">
      <section aria-label={t('tutor.dialog')} className="flex min-h-0 flex-1 flex-col lg:overflow-hidden lg:rounded-[18px] lg:border lg:border-bl-line lg:bg-white">
      <div aria-live="polite" className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-[480px] flex-col gap-3 px-4 pb-4 pt-1.5 lg:max-w-none lg:px-5 lg:pt-5">
          {conversation.isPending ? <LoadingBlock rows={2} /> : null}
          {loadError ? <ErrorNote error={loadError} onRetry={() => conversation.refetch()} /> : null}

          {hasMore ? (
            <button type="button" onClick={() => void loadOlder()} className="min-h-11 border-0 bg-transparent text-center text-sm font-semibold text-bl-ink2">
              {t('tutor.earlier')}
            </button>
          ) : null}

          {lines.map((line) =>
            line.role === 'student' ? (
              <div
                key={line.key}
                className="max-w-[82%] self-end whitespace-pre-wrap rounded-[16px_16px_4px_16px] bg-bl-ink px-3.5 py-3 text-[15px] leading-[1.45] text-white lg:max-w-[78%]"
              >
                {line.text}
              </div>
            ) : line.pending && !line.text ? (
              <div
                key={line.key}
                className="flex items-center gap-1.5 self-start rounded-[16px_16px_16px_4px] border border-bl-line bg-white px-3.5 py-3 text-sm text-bl-ink2"
              >
                {t('tutor.typing')}
              </div>
            ) : (
              <div
                key={line.key}
                className="max-w-[88%] self-start whitespace-pre-wrap rounded-[16px_16px_16px_4px] border border-bl-line bg-white p-3.5 text-[15px] leading-normal lg:max-w-[78%] lg:bg-bl-bg"
              >
                {line.visuals?.length ? line.text.trimEnd() : line.text}
                {line.visuals?.length ? <TutorVisualCard visual={line.visuals[0]} /> : null}
              </div>
            ),
          )}

          {chips.length && !sending && !blocked ? (
            <div role="group" aria-label={t('tutor.suggestions')} className="flex flex-wrap gap-2">
              {chips.map((chip) => (
                <button
                  key={chip}
                  type="button"
                  disabled={inputDisabled}
                  onClick={() => void send(chip)}
                  className="h-11 rounded-full border border-bl-field bg-white px-4 text-sm font-semibold text-bl-ink disabled:opacity-60"
                >
                  {chip}
                </button>
              ))}
            </div>
          ) : null}

          <div ref={endRef} />
        </div>
      </div>

      {conversationId ? (
        <form onSubmit={onSubmit} className="border-t border-bl-line bg-bl-bg lg:bg-white">
          <div className="mx-auto flex w-full max-w-[480px] flex-col gap-2 px-4 py-2.5 lg:max-w-none lg:px-5 lg:py-3.5">
            {/* D107: емтиханда не ойында жақында қате кеткен тақырыптар — тьютор оларды өзі ұсынады. */}
            {reviewTopics.length && !sending ? (
              <div className="flex flex-col gap-1.5" aria-label={t('tutor.reviewTitle')}>
                <span className="text-[13px] font-semibold text-bl-ink2">{t('tutor.reviewTitle')}</span>
                <div className="flex flex-wrap gap-1.5">
                  {reviewTopics.map((topic) => (
                    <button
                      key={topic.topic_id}
                      type="button"
                      disabled={inputDisabled}
                      onClick={() => void send(t('tutor.reviewAsk', { title: topic.title }))}
                      className="min-h-9 rounded-full border border-bl-line bg-white px-3 text-sm font-semibold text-bl-ink"
                    >
                      {topic.title}
                    </button>
                  ))}
                </div>
              </div>
            ) : null}
            {notice ? <Banner tone="info">{notice}</Banner> : null}
            {failed ? (
              <Banner tone="bad">
                <span className="flex flex-wrap items-center justify-between gap-2">
                  {failed.message}
                  <button
                    type="button"
                    disabled={sending}
                    onClick={() => void send(failed.text, failed.requestId)}
                    className="min-h-9 border-0 bg-transparent p-0 text-sm font-semibold text-bl-badtext underline"
                  >
                    {t('common.retry')}
                  </button>
                </span>
              </Banner>
            ) : null}
            <div className="flex items-end gap-2">
              <label htmlFor="tutor-ask" className="sr-only">
                {t('tutor.question')}
              </label>
              <textarea
                id="tutor-ask"
                rows={1}
                value={draft}
                maxLength={MAX_TUTOR_MESSAGE_CHARS}
                disabled={inputDisabled}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={onKeyDown}
                placeholder={t('tutor.placeholder')}
                className="box-border max-h-[120px] min-h-12 flex-1 resize-none rounded-[14px] border border-bl-field bg-white px-3.5 py-3 text-base leading-[1.4] text-bl-ink focus:outline focus:outline-2 focus:outline-offset-2 focus:outline-bl-ink disabled:opacity-60"
              />
              <button
                type="submit"
                aria-label={t('tutor.send')}
                disabled={inputDisabled || !draft.trim()}
                className="flex h-12 w-12 flex-none items-center justify-center rounded-[14px] border-0 bg-bl-btn text-white disabled:bg-bl-handle disabled:text-bl-ink3"
              >
                <SendIcon size={20} />
              </button>
            </div>
          </div>
        </form>
      ) : null}
      </section>
      <aside aria-label={t('tutor.about')} className="hidden lg:flex lg:w-[260px] lg:flex-none lg:flex-col lg:gap-3">
        <section className="flex flex-col gap-2 rounded-2xl border border-bl-line bg-white p-4">
          <h2 className="m-0 text-[15px] font-bold">{t('tutor.checkTitle')}</h2>
          <span className="text-sm leading-[1.45] text-bl-ink3">{t('tutor.checkText')}</span>
          <ButtonLink to="/exam" size="md">
            {t('tutor.toExam')}
          </ButtonLink>
        </section>
      </aside>
      </div>
    </AppShell>
  );
}
