// Сыныптар (api §5.2, D25, D33, D38, D83): барлық әрекет security definer RPC арқылы өтеді.
import type { PostgrestError } from '@supabase/supabase-js';

import { localizedRecord, tr } from '@/i18n';
import { supabase } from '@/integrations/supabase/client';

export interface TeacherClass {
  class_id: string;
  title: string;
  subject_id: string;
  subject: string;
  join_code: string;
  created_at: string;
  member_count: number;
}

export interface RosterStudent {
  class_id: string;
  student_id: string;
  full_name: string;
  avatar_url: string | null;
  joined_at: string;
}

export interface ClassPreview {
  class_id: string;
  title: string;
  subject_id: string;
  subject: string;
  teacher_name: string;
}

export interface StudentClass {
  class_id: string;
  title: string;
  subject_id: string;
  subject: string;
  teacher_id: string;
  teacher_name: string;
  joined_at: string;
}

export interface SubjectOption {
  id: string;
  name_kk: string;
  name_ru?: string | null;
  name_en?: string | null;
}

const MESSAGES: Record<string, string> = localizedRecord({
  FORBIDDEN: 'err.FORBIDDEN',
  CLASS_NOT_FOUND: 'err.CLASS_NOT_FOUND',
  RATE_LIMITED: 'err.RATE_LIMITED',
  INVALID_TITLE: 'err.INVALID_TITLE',
  SUBJECT_NOT_FOUND: 'err.SUBJECT_NOT_FOUND',
  JOIN_CODE_EXHAUSTED: 'err.JOIN_CODE_EXHAUSTED',
  CHAT_NOT_ALLOWED: 'err.CHAT_NOT_ALLOWED',
  CHAT_READ_ONLY: 'err.CHAT_READ_ONLY',
  CHAT_NOT_FOUND: 'err.CHAT_NOT_FOUND',
  INVALID_EMAIL: 'err.INVALID_EMAIL',
  OWN_EMAIL: 'err.OWN_EMAIL',
  DUPLICATE_REQUEST: 'err.DUPLICATE_REQUEST',
  REQUEST_NOT_FOUND: 'err.REQUEST_NOT_FOUND',
  ALERT_NOT_FOUND: 'err.ALERT_NOT_FOUND',
  INVALID_RESOLUTION: 'err.INVALID_RESOLUTION',
  LESSON_HIDDEN: 'err.LESSON_HIDDEN',
  LESSON_NOT_FOUND: 'err.LESSON_NOT_FOUND',
  INVALID_STATUS: 'err.INVALID_STATUS',
  lessons_publish_check: 'err.lessons_publish_check',
  // Басқарма мен рөлдер (D90)
  INVALID_NAME: 'err.INVALID_NAME',
  INVALID_REGION: 'err.INVALID_REGION',
  DEPARTMENT_NOT_FOUND: 'err.DEPARTMENT_NOT_FOUND',
  USER_NOT_FOUND: 'err.USER_NOT_FOUND',
  ROLE_CONFLICT: 'err.ROLE_CONFLICT',
  ALREADY_HEAD: 'err.ALREADY_HEAD',
  TEACHER_HAS_CLASSES: 'err.TEACHER_HAS_CLASSES',
  ALREADY_IN_DEPARTMENT: 'err.ALREADY_IN_DEPARTMENT',
  ROLE_NOT_ASSIGNABLE: 'err.ROLE_NOT_ASSIGNABLE',
  CANNOT_CHANGE_SELF: 'err.CANNOT_CHANGE_SELF',
  NOT_FOUND: 'err.NOT_FOUND',
  LESSON_IS_DRAFT: 'err.LESSON_IS_DRAFT',
  // Аккаунтты жою (D91)
  LAST_OWNER: 'err.LAST_OWNER',
  ACCOUNT_LINKED_DATA: 'err.ACCOUNT_LINKED_DATA',
});

export class ClassesApiError extends Error {
  constructor(message: string, readonly code: string) {
    super(message);
    this.name = 'ClassesApiError';
  }
}

/** PostgREST қатесін қазақша хабарламаға айналдырады (RPC `raise exception 'CODE'` пен check атауы бойынша). */
export function fail(error: PostgrestError): never {
  const constraint = Object.keys(MESSAGES).find((key) => key.includes('_check') && error.message.includes(key));
  const code = constraint ?? (error.message in MESSAGES ? error.message : error.code || 'ERROR');
  throw new ClassesApiError(MESSAGES[code] ?? tr('err.default'), code);
}

// Қазақша пернетақтада кириллица әрпі латынға ұқсас басылады: А, В, Е, К, М, Н, Р, С, Т, Х, У.
const CYRILLIC_LOOKALIKES: Record<string, string> = {
  А: 'A', В: 'B', Е: 'E', К: 'K', М: 'M', Н: 'H', Р: 'P', С: 'C', Т: 'T', Х: 'X', У: 'Y',
};

/** Клиент енгізген кодты бас әріпке айналдырады, бос орынды алып тастайды (api §5.2). */
export function normalizeJoinCode(value: string): string {
  return value
    .toUpperCase()
    .replace(/[АВЕКМНРСТХУ]/g, (letter) => CYRILLIC_LOOKALIKES[letter] ?? letter)
    .replace(/[^0-9A-Z]/g, '')
    .slice(0, 6);
}

export const JOIN_CODE_PATTERN = /^[2-9A-HJKMNP-Z]{6}$/;

export async function listSubjects(): Promise<SubjectOption[]> {
  // D103: '*' — name_en бағаны көші-қон қолданылғанға дейін жоқ, сондықтан аты аталмайды.
  const { data, error } = await supabase.from('subjects').select('*').order('sort_order');
  if (error) fail(error);
  return (data ?? []) as SubjectOption[];
}

export async function teacherClasses(): Promise<TeacherClass[]> {
  const { data, error } = await supabase.rpc('teacher_classes');
  if (error) fail(error);
  return data ?? [];
}

export async function createClass(title: string, subjectId: string): Promise<{ class_id: string; join_code: string }> {
  const { data, error } = await supabase.rpc('create_class', { p_title: title, p_subject_id: subjectId });
  if (error) fail(error);
  const created = data?.[0];
  if (!created) throw new ClassesApiError(tr('err.classNotCreated'), 'EMPTY');
  return created;
}

export async function rotateJoinCode(classId: string): Promise<string> {
  const { data, error } = await supabase.rpc('rotate_join_code', { p_class_id: classId });
  if (error) fail(error);
  return data;
}

export async function classRoster(classId?: string): Promise<RosterStudent[]> {
  const { data, error } = await supabase.rpc('class_roster', { p_class_id: classId ?? null });
  if (error) fail(error);
  return data ?? [];
}

export async function removeClassMember(classId: string, studentId: string): Promise<void> {
  const { error } = await supabase.rpc('remove_class_member', { p_class_id: classId, p_student_id: studentId });
  if (error) fail(error);
}

/** Код табылмаса null қайтарады. */
export async function previewClass(code: string): Promise<ClassPreview | null> {
  const { data, error } = await supabase.rpc('preview_class', { p_code: normalizeJoinCode(code) });
  if (error) fail(error);
  return data?.[0] ?? null;
}

/** Код табылмаса null қайтарады; қайта қосылу қате емес. */
export async function joinClass(code: string): Promise<string | null> {
  const { data, error } = await supabase.rpc('join_class', { p_code: normalizeJoinCode(code) });
  if (error) fail(error);
  return data ?? null;
}

export async function myClasses(): Promise<StudentClass[]> {
  const { data, error } = await supabase.rpc('my_classes');
  if (error) fail(error);
  return data ?? [];
}

export async function setUserRole(userId: string, role: 'student' | 'teacher' | 'parent'): Promise<void> {
  const { error } = await supabase.rpc('admin_set_user_role', { p_user_id: userId, p_role: role });
  if (error) fail(error);
}

export const classKeys = {
  teacherClasses: ['classes', 'teacher'] as const,
  roster: (classId?: string) => ['classes', 'roster', classId ?? 'all'] as const,
  mine: ['classes', 'mine'] as const,
  subjects: ['classes', 'subjects'] as const,
};
