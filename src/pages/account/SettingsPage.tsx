// Жеке деректер / Баптаулар — барлық рөлге ортақ (дизайн: Settings.dc.html, ParentSettings.dc.html).
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

import AppShell from '@/components/bl/AppShell';
import Avatar from '@/components/bl/Avatar';
import { CameraIcon, PlusIcon } from '@/components/bl/icons';
import {
  Banner,
  Button,
  ConfirmSheet,
  ErrorNote,
  Field,
  LoadingBlock,
  ListGroup,
  ListRow,
  Page,
  PageTitle,
  Section,
  TextInput,
  TopBar,
} from '@/components/bl/ui';
import LanguageSwitcher from '@/components/bl/LanguageSwitcher';
import { ROLE_TITLE } from '@/components/bl/nav';
import { useT, type MessageKey } from '@/i18n';
import { useAuth, type UserRole } from '@/lib/auth-context';
import { JOIN_CODE_PATTERN, normalizeJoinCode } from '@/lib/classes-api';
import {
  cancelDepartmentRequest,
  deleteMyAccount,
  departmentKeys,
  leaveDepartment,
  myDepartment,
  requestDepartmentJoin,
} from '@/lib/departments-api';
import {
  incomingParentRequests,
  myChildren,
  outgoingParentRequests,
  platformKeys,
} from '@/lib/platform-api';
import { listNotifications, notificationKeys } from '@/lib/notifications-api';
import { fetchGrade, GRADES, removeAllAvatars, updateFullName, updateGrade } from '@/lib/profile-api';



function AvatarButton({ name, url, size }: { name: string; url?: string; size: 'md' | 'xl' }) {
  const { t } = useT();
  const badge = size === 'xl' ? 'h-[26px] w-[26px] -right-0.5 -bottom-0.5 border-bl-bg' : 'h-[22px] w-[22px] -right-[3px] -bottom-[3px] border-white';
  return (
    <Link to="/settings/avatar" aria-label={t('settings.changeAvatarAria')} className="relative flex-none rounded-full no-underline">
      <Avatar name={name} url={url} size={size} />
      <span
        aria-hidden="true"
        className={`absolute flex items-center justify-center rounded-full border-2 bg-bl-btn text-white ${badge}`}
      >
        <CameraIcon size={size === 'xl' ? 14 : 12} />
      </span>
    </Link>
  );
}

function ParentChildren() {
  const { t } = useT();
  const children = useQuery({ queryKey: platformKeys.children, queryFn: myChildren });
  const requests = useQuery({ queryKey: platformKeys.outgoing, queryFn: outgoingParentRequests });
  const pending = (requests.data ?? []).filter((r) => r.status === 'pending');

  return (
    <Section label={t('settings.children')}>
      {children.isError ? <ErrorNote error={children.error} onRetry={() => children.refetch()} /> : null}
      <ListGroup>
        {(children.data ?? []).map((c) => (
          <div key={c.student_id} className="flex items-center gap-3 px-3.5 py-3">
            <Avatar name={c.full_name} url={c.avatar_url} tone="soft" />
            <span className="flex min-w-0 flex-1 flex-col gap-0.5">
              <span className="truncate text-[15px] font-semibold">{c.full_name}</span>
              <span className="text-[13px] font-semibold text-bl-oktext">{t('settings.confirmed')}</span>
            </span>
          </div>
        ))}
        {pending.map((r) => (
          <div key={r.id} className="flex items-center gap-3 px-3.5 py-3">
            <span
              aria-hidden="true"
              className="flex h-11 w-11 flex-none items-center justify-center rounded-full border border-dashed border-bl-dash bg-bl-bg text-[15px] font-bold text-bl-ink3"
            >
              {r.child_email.charAt(0).toUpperCase()}
            </span>
            <span className="flex min-w-0 flex-1 flex-col gap-0.5">
              <span className="truncate text-[15px] font-semibold">{r.child_email}</span>
              <span className="text-[13px] text-bl-ink2">{t('settings.awaitingChild')}</span>
            </span>
          </div>
        ))}
        <Link
          to="/parent/link"
          className="flex min-h-[52px] items-center gap-2.5 px-4 text-[15px] font-semibold text-bl-ink no-underline hover:bg-[#FBFAF8]"
        >
          <PlusIcon size={18} />
          {t('settings.addChild')}
        </Link>
      </ListGroup>
    </Section>
  );
}

// Мұғалім басқарма кодымен өтінім береді; басшы растағанда оқушы аккаунты мұғалім рөлін алады (D90).
function DepartmentSection({ role }: { role: UserRole }) {
  const queryClient = useQueryClient();
  const { t } = useT();
  const { refreshUser } = useAuth();
  const mine = useQuery({ queryKey: departmentKeys.mine, queryFn: myDepartment });
  const [code, setCode] = useState('');
  const [notFound, setNotFound] = useState(false);
  const [confirmLeave, setConfirmLeave] = useState(false);
  const refresh = () => queryClient.invalidateQueries({ queryKey: departmentKeys.mine });

  const send = useMutation({
    mutationFn: () => requestDepartmentJoin(code),
    onSuccess: async (r) => {
      if (!r) {
        setNotFound(true);
        return;
      }
      setCode('');
      await refresh();
    },
  });
  const cancel = useMutation({ mutationFn: cancelDepartmentRequest, onSuccess: refresh });
  const leave = useMutation({
    mutationFn: leaveDepartment,
    onSuccess: async () => {
      setConfirmLeave(false);
      await refresh();
    },
  });

  const d = mine.data;
  // Басшы растаған соң рөл «мұғалім» болады: оқушы интерфейсінен мұғалімге көшеміз.
  useEffect(() => {
    if (d?.member_role === 'teacher' && d.status === 'active' && role === 'student') void refreshUser();
  }, [d?.member_role, d?.status, role, refreshUser]);

  const valid = JOIN_CODE_PATTERN.test(code);

  return (
    <section aria-labelledby="dept-title" className="flex flex-col gap-2.5 rounded-2xl border border-bl-line bg-white p-4">
      <h2 id="dept-title" className="m-0 text-base font-bold">
        {t('dept.title')}
      </h2>
      {mine.isLoading ? <LoadingBlock rows={1} /> : null}
      {mine.isError ? <ErrorNote error={mine.error} onRetry={() => mine.refetch()} /> : null}
      {mine.isSuccess && !d ? (
        <form
          className="flex flex-col gap-2.5"
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) send.mutate();
          }}
        >
          <p className="m-0 text-sm leading-[1.45] text-bl-ink3">
            {role === 'teacher' ? t('dept.hint.teacher') : t('dept.hint.student')}
          </p>
          <label htmlFor="dept-code" className="text-sm font-semibold">
            {t('dept.code')}
          </label>
          <div className="flex gap-2">
            <input
              id="dept-code"
              type="text"
              inputMode="text"
              autoComplete="off"
              autoCapitalize="characters"
              spellCheck={false}
              maxLength={6}
              value={code}
              aria-invalid={notFound || undefined}
              aria-describedby={notFound ? 'dept-code-error' : undefined}
              onChange={(e) => {
                setCode(normalizeJoinCode(e.target.value));
                setNotFound(false);
              }}
              placeholder="K7M2QX"
              className="box-border h-12 min-w-0 flex-1 rounded-xl border border-bl-field bg-white px-3.5 text-lg font-semibold uppercase tracking-[0.14em] focus:outline focus:outline-2 focus:outline-offset-2 focus:outline-bl-ink"
            />
            <Button type="submit" size="md" full={false} className="h-12" disabled={!valid} loading={send.isPending}>
              {t('dept.send')}
            </Button>
          </div>
          {notFound ? (
            <p id="dept-code-error" role="alert" className="m-0 text-sm font-semibold text-bl-danger">
              {t('dept.notFound')}
            </p>
          ) : null}
          {send.isError ? <ErrorNote error={send.error} /> : null}
        </form>
      ) : null}
      {d?.member_role === 'teacher' && d.status === 'pending' ? (
        <>
          <div className="flex flex-col gap-1 rounded-xl bg-bl-warnbg px-3.5 py-3 text-bl-warntext">
            <span className="text-[15px] font-semibold">{d.name}</span>
            <span className="text-sm">{t('dept.pending')}</span>
          </div>
          <Button variant="secondary" size="sm" full={false} className="self-start" loading={cancel.isPending} onClick={() => cancel.mutate()}>
            {t('dept.cancel')}
          </Button>
          {cancel.isError ? <ErrorNote error={cancel.error} /> : null}
        </>
      ) : null}
      {d?.member_role === 'teacher' && d.status === 'active' ? (
        <>
          <div className="flex flex-col gap-0.5">
            <span className="text-[15px] font-semibold">{d.name}</span>
            <span className="text-sm text-bl-ink2">{d.region ? `${d.region} · ` : ''}{t('dept.memberOf')}</span>
          </div>
          <Button variant="secondary" size="sm" full={false} className="self-start text-bl-danger" onClick={() => setConfirmLeave(true)}>
            {t('dept.leave')}
          </Button>
          <ConfirmSheet
            open={confirmLeave}
            onClose={() => setConfirmLeave(false)}
            title={t('dept.leaveTitle')}
            description={t('dept.leaveText')}
            confirmLabel={t('dept.leaveConfirm')}
            busy={leave.isPending}
            onConfirm={() => leave.mutate()}
          />
          {leave.isError ? <ErrorNote error={leave.error} /> : null}
        </>
      ) : null}
      {d?.member_role === 'head' ? (
        <div className="flex flex-col gap-0.5">
          <span className="text-[15px] font-semibold">{d.name}</span>
          <span className="text-sm text-bl-ink2">{t('dept.headOf', { code: d.join_code })}</span>
        </div>
      ) : null}
    </section>
  );
}

const DELETE_EXTRA: Partial<Record<UserRole, MessageKey>> = {
  teacher: 'delete.extra.teacher',
  head: 'delete.extra.head',
  parent: 'delete.extra.parent',
};

/** D107: оқушы сыныбын өзі көрсетеді — тьютор мен «бүкіл пән» емтиханы соған бейімделеді. */
function GradeField({ userId }: { userId: string }) {
  const { t } = useT();
  const queryClient = useQueryClient();
  const grade = useQuery({ queryKey: ['profile', 'grade', userId], queryFn: () => fetchGrade(userId) });
  const save = useMutation({
    mutationFn: (value: number | null) => updateGrade(userId, value),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['profile', 'grade', userId] }),
  });
  return (
    <Field
      label={t('settings.grade')}
      htmlFor="settings-grade"
      hint={t('settings.gradeHint')}
      error={save.isError ? (save.error as Error).message : undefined}
    >
      <select
        id="settings-grade"
        className="h-[52px] w-full rounded-[14px] border border-bl-line bg-white px-3.5 text-base text-bl-ink"
        value={grade.data ?? ''}
        disabled={grade.isLoading || save.isPending}
        onChange={(e) => save.mutate(e.target.value ? Number(e.target.value) : null)}
      >
        <option value="">{t('settings.gradeNone')}</option>
        {GRADES.map((value) => (
          <option key={value} value={value}>
            {t('settings.gradeOption', { n: value })}
          </option>
        ))}
      </select>
    </Field>
  );
}

function DeleteAccount({ role }: { role: UserRole }) {
  const { user, logout } = useAuth();
  const { t } = useT();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const del = useMutation({
    mutationFn: async () => {
      // Бакет ашық: сурет аккаунттан кейін қалып қоймас үшін алдымен өшіріледі.
      await removeAllAvatars(user!.id, user!.avatarUrl).catch(() => undefined);
      await deleteMyAccount();
    },
    onSuccess: async () => {
      await logout().catch(() => undefined);
      navigate('/', { replace: true });
    },
    onError: () => setOpen(false),
  });
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="h-11 self-start border-0 bg-transparent p-0 text-[15px] font-semibold text-bl-danger"
      >
        {t('delete.button')}
      </button>
      {del.isError ? <ErrorNote error={del.error} /> : null}
      <ConfirmSheet
        open={open}
        onClose={() => setOpen(false)}
        title={t('delete.title')}
        description={t('delete.text', { extra: DELETE_EXTRA[role] ? t(DELETE_EXTRA[role]!) : '' })}
        confirmLabel={t('delete.confirm')}
        busy={del.isPending}
        onConfirm={() => del.mutate()}
      />
    </>
  );
}

export default function SettingsPage() {
  const { user, refreshUser, logout } = useAuth();
  const { t } = useT();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [name, setName] = useState(user?.fullName ?? '');
  const [saved, setSaved] = useState(false);
  const role = user?.role ?? 'student';

  useEffect(() => setName(user?.fullName ?? ''), [user?.fullName]);

  const incoming = useQuery({
    queryKey: platformKeys.incoming,
    queryFn: incomingParentRequests,
    enabled: role === 'student',
  });
  const pendingIncoming = (incoming.data ?? []).filter((r) => r.status === 'pending').length;
  const notifications = useQuery({ queryKey: notificationKeys.list, queryFn: () => listNotifications(), enabled: role !== 'student' });
  const unread = (notifications.data ?? []).filter((n) => !n.is_read).length;
  const notificationsRow = (
    <ListRow to="/notifications" trailing={unread ? t('settings.unread', { n: unread }) : undefined}>
      {t('settings.notifications')}
    </ListRow>
  );

  const saveName = useMutation({
    mutationFn: () => updateFullName(user!.id, name),
    onSuccess: async () => {
      setSaved(true);
      await refreshUser();
      void queryClient.invalidateQueries();
    },
  });

  const signOut = async () => {
    await logout();
    navigate('/', { replace: true });
  };

  if (!user) return null;
  const dirty = name.trim().length >= 3 && name.trim() !== user.fullName;

  if (role === 'parent') {
    return (
      <AppShell>
        <Page>
          <PageTitle title={t('settings.title')} />
          <div className="flex items-center gap-3.5 rounded-2xl border border-bl-line bg-white p-3.5">
            <AvatarButton name={user.fullName} url={user.avatarUrl} size="md" />
            <span className="flex min-w-0 flex-col gap-0.5">
              <span className="truncate text-[17px] font-semibold">{user.fullName}</span>
              <span className="truncate text-sm text-bl-ink2">{t('settings.parentLine', { email: user.email })}</span>
            </span>
          </div>
          <ParentChildren />
          <ListGroup>
            {notificationsRow}
            <ListRow to="/settings/password">{t('settings.password')}</ListRow>
            <ListRow onClick={signOut}>{t('settings.signOut')}</ListRow>
          </ListGroup>
          <Section label={t('language.title')}>
            <LanguageSwitcher />
          </Section>
          <DeleteAccount role={role} />
        </Page>
      </AppShell>
    );
  }

  return (
    <AppShell nav={role !== 'student'}>
      {role === 'student' ? <TopBar back="/profile" backLabel={t('settings.backToProfile')} title={t('settings.personal')} /> : null}
      <Page className={role === 'student' ? 'pt-2' : undefined}>
        {role !== 'student' ? <PageTitle title={t('settings.title')} /> : null}
        <div className="flex items-center gap-3.5">
          <AvatarButton name={name || user.fullName} url={user.avatarUrl} size="xl" />
          <span className="flex min-w-0 flex-col gap-0.5">
            <span className="truncate text-lg font-bold">{name || user.fullName}</span>
            <span className="text-sm text-bl-ink2">{t(ROLE_TITLE[role])}</span>
            <Link to="/settings/avatar" className="text-sm font-semibold text-bl-ink">
              {t('settings.changePhoto')}
            </Link>
          </span>
        </div>

        <section className="flex flex-col gap-3.5">
          <Field
            label={t('settings.name')}
            htmlFor="settings-name"
            hint={role === 'student' ? t('settings.nameHint.student') : t('settings.nameHint.other')}
            error={saveName.isError ? (saveName.error as Error).message : undefined}
          >
            <TextInput
              id="settings-name"
              type="text"
              autoComplete="name"
              maxLength={180}
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                setSaved(false);
              }}
            />
          </Field>
          <div className="flex flex-col gap-2">
            <span className="text-sm font-semibold">{t('settings.email')}</span>
            <span className="flex h-[52px] items-center truncate rounded-[14px] bg-bl-soft px-3.5 text-base text-bl-ink3">{user.email}</span>
          </div>
          {dirty ? (
            <Button size="md" onClick={() => saveName.mutate()} loading={saveName.isPending}>
              {saveName.isPending ? t('settings.saving') : t('settings.save')}
            </Button>
          ) : null}
          {saved && !dirty ? <Banner tone="good">{t('settings.saved')}</Banner> : null}
          {role === 'student' ? <GradeField userId={user.id} /> : null}
        </section>

        <ListGroup>
          <ListRow to="/settings/password">{t('settings.password')}</ListRow>
          {role === 'student' ? (
            <ListRow to="/notifications" trailing={pendingIncoming ? t('settings.requests', { n: pendingIncoming }) : undefined}>
              {t('settings.parentLink')}
            </ListRow>
          ) : null}
          {role !== 'student' ? notificationsRow : null}
          {role !== 'student' ? <ListRow onClick={signOut}>{t('settings.signOut')}</ListRow> : null}
        </ListGroup>

        <Section label={t('language.title')}>
          <LanguageSwitcher />
        </Section>

        {role === 'student' || role === 'teacher' || role === 'head' ? <DepartmentSection role={role} /> : null}

        <DeleteAccount role={role} />
      </Page>
    </AppShell>
  );
}
