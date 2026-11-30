// D103: платформаның тілі — kk (әдепкі), ru, en. Таңдау localStorage-та ('bilim.locale') сақталады және әр API
// сұранысына `X-Lang` тақырыбымен жіберіледі. Тіл жоқ не белгісіз болса — kk: қазақ ағыны бұрынғыдай.
export type Locale = 'kk' | 'ru' | 'en';

export const LOCALES: readonly Locale[] = ['kk', 'ru', 'en'];
export const DEFAULT_LOCALE: Locale = 'kk';
export const LOCALE_STORAGE_KEY = 'bilim.locale';
export const LANG_HEADER = 'X-Lang';

export function isLocale(value: unknown): value is Locale {
  return value === 'kk' || value === 'ru' || value === 'en';
}

function readStored(): Locale | null {
  if (typeof window === 'undefined') return null;
  try {
    const saved = window.localStorage.getItem(LOCALE_STORAGE_KEY);
    return isLocale(saved) ? saved : null;
  } catch {
    return null;
  }
}

let current: Locale = readStored() ?? DEFAULT_LOCALE;
const listeners = new Set<(locale: Locale) => void>();
// index.html-де lang="kk": сақталған тіл басқа болса, бет ашылғанда-ақ түзетеміз (экран оқитын құралдар үшін).
if (typeof document !== 'undefined') document.documentElement.lang = current;

export function getLocale(): Locale {
  return current;
}

export function setLocale(locale: Locale): void {
  if (!isLocale(locale) || locale === current) return;
  current = locale;
  try {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  } catch {
    // жазу мүмкін болмаса (жеке режим), таңдау тек осы бетте қалады
  }
  if (typeof document !== 'undefined') document.documentElement.lang = locale;
  listeners.forEach((listener) => listener(locale));
}

export function subscribeLocale(listener: (locale: Locale) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Әр backend сұранысына: `{ 'X-Lang': 'kk' | 'ru' | 'en' }`. */
export function langHeaders(): Record<string, string> {
  return { [LANG_HEADER]: current };
}

/** Тесттер үшін: localStorage-тан қайта оқу. */
export function resetLocaleForTests(): void {
  current = readStored() ?? DEFAULT_LOCALE;
}
