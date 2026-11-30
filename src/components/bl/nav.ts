// Рөлдік мәзір (karta §2–§4, D90, D93): оқушы 5, мұғалім 5, ата-ана 3, басқарма әкімшісі 5, платформа иесі 5 бөлім.
import type { ComponentType } from 'react';

import {
  ChatIcon,
  ChildIcon,
  ExamIcon,
  GamesIcon,
  LessonsIcon,
  PanelIcon,
  ProfileIcon,
  ReviewIcon,
  SettingsIcon,
  ShieldIcon,
  TutorIcon,
  UsersIcon,
} from '@/components/bl/icons';
import type { MessageKey } from '@/i18n';
import type { UserRole } from '@/lib/auth-context';

export type NavItem = {
  to: string;
  labelKey: MessageKey;   // D103: мәтін — i18n сөздігінен (src/i18n/messages/nav.ts)
  icon: ComponentType<{ size?: number }>;
  match: (path: string) => boolean;
};

const starts =
  (...prefixes: string[]) =>
  (path: string) =>
    prefixes.some((p) => path === p || path.startsWith(`${p}/`));

export const NAV: Record<UserRole, NavItem[]> = {
  student: [
    { to: '/ai-tutor', labelKey: 'nav.tutor', icon: TutorIcon, match: starts('/ai-tutor') },
    { to: '/exam', labelKey: 'nav.exam', icon: ExamIcon, match: (p) => starts('/exam')(p) && !p.startsWith('/exam/profile') },
    { to: '/games', labelKey: 'nav.games', icon: GamesIcon, match: starts('/games') },
    { to: '/lessons', labelKey: 'nav.lessons', icon: LessonsIcon, match: starts('/lessons', '/lab') },
    {
      to: '/profile',
      labelKey: 'nav.profile',
      icon: ProfileIcon,
      match: starts('/profile', '/settings', '/notifications', '/classes', '/chat', '/exam/profile'),
    },
  ],
  teacher: [
    {
      to: '/teacher',
      labelKey: 'nav.panel',
      icon: PanelIcon,
      match: (p) =>
        p === '/teacher' || starts('/teacher/classes', '/teacher/students', '/teacher/games', '/settings', '/games', '/notifications')(p),
    },
    { to: '/teacher/review', labelKey: 'nav.review', icon: ReviewIcon, match: starts('/teacher/review', '/teacher/grades') },
    // D93: мұғалім де тақырып жазып, емтихан тапсырмаларын құра алады.
    { to: '/exam', labelKey: 'nav.exam', icon: ExamIcon, match: starts('/exam') },
    { to: '/teacher/lessons', labelKey: 'nav.lessons', icon: LessonsIcon, match: starts('/teacher/lessons', '/lessons', '/lab') },
    { to: '/chat', labelKey: 'nav.chat', icon: ChatIcon, match: starts('/chat') },
  ],
  parent: [
    { to: '/parent', labelKey: 'nav.child', icon: ChildIcon, match: starts('/parent') },
    { to: '/chat', labelKey: 'nav.chat', icon: ChatIcon, match: starts('/chat') },
    { to: '/settings', labelKey: 'nav.settings', icon: SettingsIcon, match: starts('/settings', '/notifications') },
  ],
  // Білім басқармасының әкімшісі (басшысы): тек өз басқармасының мұғалімдері мен оқушылары.
  head: [
    { to: '/department', labelKey: 'nav.department', icon: PanelIcon, match: (p) => p === '/department' || p === '/dashboard' },
    { to: '/department/teachers', labelKey: 'nav.teachers', icon: UsersIcon, match: starts('/department/teachers') },
    { to: '/department/students', labelKey: 'nav.students', icon: ChildIcon, match: starts('/department/students') },
    { to: '/manage-lessons', labelKey: 'nav.moderation', icon: ShieldIcon, match: starts('/manage-lessons', '/lessons') },
    { to: '/settings', labelKey: 'nav.settings', icon: SettingsIcon, match: starts('/settings', '/notifications') },
  ],
  // Платформа иесі (ішкі рөл атауы — admin).
  admin: [
    { to: '/departments', labelKey: 'nav.departments', icon: PanelIcon, match: starts('/departments', '/dashboard') },
    { to: '/manage-users', labelKey: 'nav.users', icon: UsersIcon, match: starts('/manage-users') },
    { to: '/subjects', labelKey: 'nav.subjects', icon: LessonsIcon, match: starts('/subjects') },
    { to: '/manage-lessons', labelKey: 'nav.moderation', icon: ShieldIcon, match: starts('/manage-lessons', '/lessons') },
    { to: '/settings', labelKey: 'nav.settings', icon: SettingsIcon, match: starts('/settings', '/notifications') },
  ],
};

export const ROLE_TITLE: Record<UserRole, MessageKey> = {
  student: 'role.student',
  teacher: 'role.teacher',
  parent: 'role.parent',
  head: 'role.head',
  admin: 'role.admin',
};

export function homePathFor(role?: UserRole | null): string {
  if (role === 'teacher') return '/teacher';
  if (role === 'parent') return '/parent';
  if (role === 'head') return '/department';
  if (role === 'admin') return '/departments';
  return '/ai-tutor';
}
