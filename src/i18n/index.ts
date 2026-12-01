// D103: frontend i18n. Пайдалану: `const { t } = useT(); t('games.create.title')`.
// Компоненттен тыс (API клиенті, утилита): `tr('common.network')` — ағымдағы тіл.
import { useMemo, useSyncExternalStore } from 'react';

import { getLocale, setLocale, subscribeLocale, type Locale } from '@/lib/locale';

import { createTranslator, type Params } from './core';
import { account } from './messages/account';
import { admin } from './messages/admin';
import { auth } from './messages/auth';
import { common } from './messages/common';
import { errors } from './messages/errors';
import { exam } from './messages/exam';
import { games } from './messages/games';
import { lab } from './messages/lab';
import { nav } from './messages/nav';
import { social } from './messages/social';
import { teacher } from './messages/teacher';
import { tutor } from './messages/tutor';

const SETS = [common, nav, auth, account, games, exam, tutor, teacher, admin, social, lab, errors];

export type MessageKey =
  | keyof typeof common.kk
  | keyof typeof nav.kk
  | keyof typeof auth.kk
  | keyof typeof account.kk
  | keyof typeof games.kk
  | keyof typeof exam.kk
  | keyof typeof tutor.kk
  | keyof typeof teacher.kk
  | keyof typeof admin.kk
  | keyof typeof social.kk
  | keyof typeof lab.kk
  | keyof typeof errors.kk;

const translate = createTranslator(SETS as never);

export type T = (key: MessageKey, params?: Params) => string;

export function translator(locale: Locale): T {
  return (key, params) => translate(locale, key, params);
}

/** Қойындының атауы: index.html-дегі қазақша атау тілге қарай ауысады. Бет өз атауын қойса (404), оған тимейміз. */
function syncAppTitle(locale: Locale): void {
  if (typeof document === 'undefined') return;
  const known = (['kk', 'ru', 'en'] as const).map((l) => translate(l, 'common.appTitle'));
  if (known.includes(document.title)) document.title = translate(locale, 'common.appTitle');
}
syncAppTitle(getLocale());
subscribeLocale(syncAppTitle);

/** Компоненттен тыс: ағымдағы тілмен. */
export function tr(key: MessageKey, params?: Params): string {
  return translate(getLocale(), key, params);
}

/** Модуль деңгейіндегі кесте: әр мән оқылған сәтте ағымдағы тілге аударылады (getter). */
export function localizedRecord<K extends string | number>(keys: Record<K, MessageKey>): Record<K, string> {
  const out = {} as Record<K, string>;
  for (const [id, key] of Object.entries(keys) as [K, MessageKey][]) {
    Object.defineProperty(out, id, { enumerable: true, get: () => tr(key) });
  }
  return out;
}

export function useLocale(): Locale {
  return useSyncExternalStore(subscribeLocale, getLocale, getLocale);
}

/** Тіл ауысқанда компонент қайта салынады. */
export function useT(): { t: T; locale: Locale; setLocale: (locale: Locale) => void } {
  const locale = useLocale();
  return useMemo(() => ({ t: translator(locale), locale, setLocale }), [locale]);
}

/** Intl пішімдері: күн мен сан тілге қарай. */
export function intlLocale(locale: Locale): string {
  return locale === 'kk' ? 'kk-KZ' : locale === 'ru' ? 'ru-RU' : 'en-US';
}

export { type Locale };
