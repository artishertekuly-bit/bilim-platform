// Чат беттеріне ортақ кілттер мен уақыт пішімі.
import { intlLocale, localizedRecord, tr } from '@/i18n';
import type { UserRole } from '@/lib/auth-context';
import { getLocale } from '@/lib/locale';

export const chatKeys = {
  threads: ['chat', 'threads'] as const,
  contacts: ['chat', 'contacts'] as const,
  messages: (threadId: string) => ['chat', 'messages', threadId] as const,
};

export const CHAT_ROLE_LABEL: Record<UserRole, string> = localizedRecord({
  student: 'role.student',
  teacher: 'role.teacher',
  parent: 'role.parent',
  head: 'role.head',
  admin: 'role.admin',
});

export function chatTime(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString(intlLocale(getLocale()), { hour: '2-digit', minute: '2-digit' });
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (d.toDateString() === yesterday.toDateString()) return tr('chat.yesterdayLc');
  return d.toLocaleDateString(intlLocale(getLocale()), { day: 'numeric', month: 'short' });
}

export function dayLabel(iso: string): string {
  const d = new Date(iso);
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return tr('chat.today');
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (d.toDateString() === yesterday.toDateString()) return tr('chat.yesterday');
  return d.toLocaleDateString(intlLocale(getLocale()), { day: 'numeric', month: 'long' });
}
