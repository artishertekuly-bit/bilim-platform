// Learner-facing copy for the nomad seasons simulation. Pure data, shared by the UI,
// the 2D/3D renderers and the tutor summary.
// D103: the text lives in src/i18n/messages/lab.ts (kk/ru/en). Each value below is a getter, so it is read
// in the current language at the moment of use; the export names and shapes are unchanged.
import { localizedRecord, tr, type MessageKey } from '@/i18n';

import type { PastureId, Season, Trend, Verdict } from './model';

export const SEASON_TITLES: Readonly<Record<Season, string>> = localizedRecord({
  spring: 'lab.season.spring',
  summer: 'lab.season.summer',
  autumn: 'lab.season.autumn',
  winter: 'lab.season.winter',
});

export interface PastureInfo {
  title: string;
  short: string;
  description: string;
}

function pasture(id: PastureId): PastureInfo {
  return {
    get title() {
      return tr(`lab.pasture.${id}.title` as MessageKey);
    },
    get short() {
      return tr(`lab.pasture.${id}.short` as MessageKey);
    },
    get description() {
      return tr(`lab.pasture.${id}.desc` as MessageKey);
    },
  };
}

export const PASTURE_INFO: Readonly<Record<PastureId, PastureInfo>> = {
  kokteu: pasture('kokteu'),
  zhailau: pasture('zhailau'),
  kuzeu: pasture('kuzeu'),
  kystau: pasture('kystau'),
};

/** Single strings of the simulation page. */
export const LAB_TEXT = {
  get modelNote() {
    return tr('lab.modelNote');
  },
  get jutNote() {
    return tr('lab.jutNote');
  },
  get objective() {
    return tr('lab.objective');
  },
  get hypothesisQuestion() {
    return tr('lab.hypQ');
  },
  get checkQuestion() {
    return tr('lab.checkQ');
  },
  get checkExplanation() {
    return tr('lab.checkExpl');
  },
};

/** An array whose items are read in the current language. */
function localizedList(keys: MessageKey[]): readonly string[] {
  const list: string[] = [];
  keys.forEach((key, index) => Object.defineProperty(list, index, { enumerable: true, get: () => tr(key) }));
  return list;
}

export const OBJECTIVES: readonly string[] = localizedList(['lab.objectives.1', 'lab.objectives.2', 'lab.objectives.3']);

function option<Id extends string>(id: Id, key: MessageKey): { id: Id; label: string } {
  return {
    id,
    get label() {
      return tr(key);
    },
  };
}

export const HYPOTHESIS_OPTIONS: readonly { id: Trend; label: string }[] = [
  option<Trend>('growth', 'lab.hyp.growth'),
  option<Trend>('stable', 'lab.hyp.stable'),
  option<Trend>('decline', 'lab.hyp.decline'),
];

export const TREND_TITLES: Readonly<Record<Trend, string>> = localizedRecord({
  growth: 'lab.trend.growth',
  stable: 'lab.trend.stable',
  decline: 'lab.trend.decline',
});

function verdict(id: Verdict): { title: string; text: string } {
  return {
    get title() {
      return tr(`lab.verdict.${id}.title` as MessageKey);
    },
    get text() {
      return tr(`lab.verdict.${id}.text` as MessageKey);
    },
  };
}

export const VERDICT_TEXT: Readonly<Record<Verdict, { title: string; text: string }>> = {
  balanced: verdict('balanced'),
  strained: verdict('strained'),
  collapse: verdict('collapse'),
};

export const CHECK_OPTIONS: readonly { id: string; label: string }[] = [
  option('rest', 'lab.check.rest'),
  option('warm', 'lab.check.warm'),
  option('water', 'lab.check.water'),
  option('farm', 'lab.check.farm'),
];

export const CHECK_CORRECT_ID = 'rest';
