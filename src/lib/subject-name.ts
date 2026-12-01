// D103: пән атауы ағымдағы тілде. public.subjects-те name_kk (міндетті), name_ru мен name_en (бар болса).
// Сервер жіберетін тізімдер (емтихан, ойын, тьютор) атауды өзі аударады; бұл — Supabase-тен тікелей оқитын беттерге.
import { getLocale, type Locale } from '@/lib/locale';

export interface SubjectNames {
  name_kk: string;
  name_ru?: string | null;
  name_en?: string | null;
}

export function subjectName(subject: SubjectNames, locale: Locale = getLocale()): string {
  if (locale === 'ru' && subject.name_ru) return subject.name_ru;
  if (locale === 'en' && subject.name_en) return subject.name_en;
  return subject.name_kk;
}
