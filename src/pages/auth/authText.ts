// Supabase Auth қателерін пайдаланушының тіліне аудару (ағылшынша жүйе мәтіні пайдаланушыға шықпайды; D103).
import { tr } from '@/i18n';

export function authErrorText(error: unknown, fallback?: string): string {
  fallback = fallback ?? tr('auth.err.generic');
  const raw = error instanceof Error ? error.message : '';
  const m = raw.toLowerCase();
  if (!m) return fallback;
  if (m.includes('invalid login credentials')) return tr('auth.err.credentials');
  if (m.includes('email not confirmed')) return tr('auth.err.emailNotConfirmed');
  if (m.includes('already registered') || m.includes('already been registered')) return tr('auth.err.registered');
  if (m.includes('token has expired') || m.includes('otp') || m.includes('invalid token')) return tr('auth.err.badCode');
  if (m.includes('rate limit') || m.includes('too many') || m.includes('security purposes')) return tr('auth.err.rate');
  if (m.includes('same') && m.includes('password')) return tr('auth.err.samePassword');
  if (m.includes('password') && (m.includes('weak') || m.includes('at least'))) return tr('auth.err.weak');
  if (m.includes('network') || m.includes('fetch')) return tr('auth.err.network');
  if (/[а-яәіңғүұқөһ]/i.test(raw)) return raw;
  return fallback;
}

export const MIN_PASSWORD = 8;

export function isEmailLike(value: string): boolean {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim());
}
