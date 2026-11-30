// D103: frontend i18n негізі — жаңа тәуелділіксіз, типтелген сөздіктер.
// * Әр модуль `defineMessages({ kk, ru, en })` береді: kk — бастапқы мәтін (прототиптегідей), ru мен en-де кілттер
//   дәл сондай болуы керек (жоқ не артық кілт — TypeScript қатесі).
// * Жоқ мән жұмыс кезінде kk-ға түседі, kk-да да жоқ болса — кілттің өзі.
// * `{name}` — мән қою; `{n, plural, one {…} few {…} many {…} other {…}}` — Intl.PluralRules бойынша көпше түр
//   (`#` — санның өзі). Қазақ тілінде сан есімнен кейін көпше жалғау жоқ: kk мәтінінде plural қажет емес.
import { DEFAULT_LOCALE, type Locale } from '@/lib/locale';

export type Messages = Record<string, string>;

export interface MessageSet<T extends Messages> {
  kk: T;
  ru: { [K in keyof T]: string };
  en: { [K in keyof T]: string };
}

export function defineMessages<const T extends Messages>(set: MessageSet<T>): MessageSet<T> {
  return set;
}

export type Params = Record<string, string | number | null | undefined>;

const PLURAL = /\{(\w+),\s*plural,\s*((?:[a-z]+\s*\{[^{}]*\}\s*)+)\}/g;
const OPTION = /([a-z]+)\s*\{([^{}]*)\}/g;
const rulesCache = new Map<string, Intl.PluralRules>();

function rulesFor(locale: Locale): Intl.PluralRules {
  let rules = rulesCache.get(locale);
  if (!rules) {
    try {
      rules = new Intl.PluralRules(locale);
    } catch {
      rules = new Intl.PluralRules('en');
    }
    rulesCache.set(locale, rules);
  }
  return rules;
}

export function format(template: string, params: Params | undefined, locale: Locale): string {
  if (!params) return template;
  const withPlurals = template.replace(PLURAL, (_, name: string, body: string) => {
    const value = Number(params[name]);
    const options: Record<string, string> = {};
    for (const match of body.matchAll(OPTION)) options[match[1]] = match[2];
    const category = Number.isFinite(value) ? rulesFor(locale).select(value) : 'other';
    const chosen = options[category] ?? options.other ?? options.many ?? Object.values(options)[0] ?? '';
    return chosen.replace(/#/g, Number.isFinite(value) ? String(value) : '');
  });
  return withPlurals.replace(/\{(\w+)\}/g, (whole, name: string) => {
    const value = params[name];
    return value === undefined || value === null ? whole : String(value);
  });
}

export function createTranslator<T extends Messages>(sets: MessageSet<T>[]) {
  const tables: Record<Locale, Record<string, string>> = { kk: {}, ru: {}, en: {} };
  for (const set of sets) {
    Object.assign(tables.kk, set.kk);
    Object.assign(tables.ru, set.ru);
    Object.assign(tables.en, set.en);
  }
  return function translate(locale: Locale, key: string, params?: Params): string {
    const value = tables[locale]?.[key] ?? tables[DEFAULT_LOCALE][key] ?? key;
    return format(value, params, locale);
  };
}
