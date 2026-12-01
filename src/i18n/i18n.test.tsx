// @vitest-environment jsdom
// D103, 5-фаза: сөздіктер мен ru/en ағыны. kk — бастапқы мәтін; ru/en-де кілттер мен {айнымалылар} дәл сондай.
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { Podium } from '@/components/games/RoomParts';
import { GAME_TITLE, GAMES } from '@/lib/games-api';
import { FINISH_TITLE, formatScore } from '@/lib/games-ui';
import { LEVEL_TITLES } from '@/lib/examiner-api';
import { LOCALE_STORAGE_KEY, resetLocaleForTests, setLocale } from '@/lib/locale';

import { tr, translator } from '.';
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

const SETS = { common, nav, auth, account, games, exam, tutor, teacher, admin, social, lab, errors };

/** `{name}` пен `{n, plural, …}` айнымалылары; plural ішіндегі `{# …}` есептелмейді. */
function variables(template: string): string[] {
  return [...new Set([...template.matchAll(/\{(\w+)(?=[},])/g)].map((m) => m[1]))].sort();
}

beforeEach(() => {
  window.localStorage.clear();
  resetLocaleForTests();
});

afterEach(() => {
  window.localStorage.removeItem(LOCALE_STORAGE_KEY);
  resetLocaleForTests();
});

describe('сөздіктер', () => {
  for (const [name, set] of Object.entries(SETS)) {
    it(`${name}: ru/en кілттері мен айнымалылары kk-мен бірдей, мәндер бос емес`, () => {
      const kkKeys = Object.keys(set.kk).sort();
      for (const lang of ['ru', 'en'] as const) {
        const table = set[lang] as Record<string, string>;
        expect(Object.keys(table).sort()).toEqual(kkKeys);
        for (const key of kkKeys) {
          const kkValue = (set.kk as Record<string, string>)[key];
          expect(table[key].trim(), `${lang} ${key}`).not.toBe('');
          expect(variables(table[key]), `${lang} ${key}`).toEqual(variables(kkValue));
        }
      }
    });
  }
});

describe('ru/en ағыны', () => {
  it('kk мәтіні өзгермейді, ru/en-де көпше түр санға қарай', () => {
    expect(formatScore(5)).toBe('5 ұпай');
    expect(formatScore(3, 'locks')).toBe('3 құлып');
    const ru = translator('ru');
    expect([1, 3, 5, 21].map((n) => ru('games.points', { n }))).toEqual(['1 очко', '3 очка', '5 очков', '21 очко']);
    expect(translator('en')('games.locks', { n: 1 })).toBe('1 lock');
    expect(translator('en')('games.locks', { n: 4 })).toBe('4 locks');
  });

  it('модуль кестелері (атау, деңгей, аяқталу) оқылған сәтте тілге ауысады', () => {
    expect(GAME_TITLE.battleship).toBe('Теңіз шайқасы');
    expect(LEVEL_TITLES[2]).toBe('Қолдану');
    setLocale('ru');
    expect(GAME_TITLE.battleship).toBe('Морской бой');
    expect(GAMES.find((g) => g.type === 'checkers')?.summary).toMatch(/^Русские шашки/);
    expect(FINISH_TITLE.bunker).toBe('Бункер закрыт');
    expect(LEVEL_TITLES[2]).toBe('Применение');
    setLocale('en');
    expect(GAME_TITLE.battleship).toBe('Battleship');
    expect(tr('nav.games')).toBe('Games');
  });

  it('подиум ru тілінде санды дұрыс септейді', () => {
    setLocale('ru');
    const rows = [1, 2, 3].map((place) => ({ place, name: `И${place}`, seat: place - 1, score: 6 - place }));
    render(<Podium rows={rows} unit="locks" />);
    expect(screen.getByText('5 замков')).toBeInTheDocument();
    expect(screen.getByText('4 замка')).toBeInTheDocument();
  });

  it('белгісіз кілт kk-ға, kk-да да жоқ болса кілттің өзіне түседі', () => {
    setLocale('en');
    expect(tr('missing.key' as never)).toBe('missing.key');
  });
});
