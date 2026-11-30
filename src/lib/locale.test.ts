// @vitest-environment jsdom
// D103, 1-фаза: тіл күйі және әр backend сұранысындағы `X-Lang` тақырыбы. Әдепкі — kk.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { createGamesApi } from './games-api';
import { getLocale, langHeaders, LOCALE_STORAGE_KEY, resetLocaleForTests, setLocale, subscribeLocale } from './locale';

beforeEach(() => {
  window.localStorage.clear();
  resetLocaleForTests();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('locale', () => {
  it('әдепкі және белгісіз сақталған мән — kk', () => {
    expect(getLocale()).toBe('kk');
    window.localStorage.setItem(LOCALE_STORAGE_KEY, 'de');
    resetLocaleForTests();
    expect(getLocale()).toBe('kk');
    expect(langHeaders()).toEqual({ 'X-Lang': 'kk' });
  });

  it('таңдау сақталады, тыңдаушыға хабарланады, html lang ауысады', () => {
    const seen: string[] = [];
    const stop = subscribeLocale((locale) => seen.push(locale));
    setLocale('en');
    stop();
    setLocale('ru');
    expect(seen).toEqual(['en']);
    expect(window.localStorage.getItem(LOCALE_STORAGE_KEY)).toBe('ru');
    expect(document.documentElement.lang).toBe('ru');
    expect(langHeaders()).toEqual({ 'X-Lang': 'ru' });
  });

  it('API сұранысы X-Lang тақырыбымен кетеді', async () => {
    const fetchMock = vi.fn(async () => new Response('[]', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    await createGamesApi('token').subjects();
    setLocale('en');
    await createGamesApi('token').subjects();
    const headers = fetchMock.mock.calls.map((call) => (call as unknown as [string, RequestInit])[1].headers as Record<string, string>);
    expect(headers.map((h) => h['X-Lang'])).toEqual(['kk', 'en']);
  });
});
