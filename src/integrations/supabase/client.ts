import { createClient } from '@supabase/supabase-js';
import type { Database } from './types';

function readEnv(name: 'VITE_SUPABASE_URL' | 'VITE_SUPABASE_PUBLISHABLE_KEY'): string | undefined {
  const value = import.meta.env[name];
  return typeof value === 'string' && value.trim() ? value.trim() : undefined;
}

function getBrowserStorage(): Storage | undefined {
  if (typeof window === 'undefined') {
    return undefined;
  }

  try {
    return window.localStorage;
  } catch {
    return undefined;
  }
}

const DEFAULT_SUPABASE_URL = 'https://xhkrvkwyvwvncywglrnv.supabase.co';

const SUPABASE_URL = readEnv('VITE_SUPABASE_URL') || DEFAULT_SUPABASE_URL;
// No key is built into the code (security audit C1): it comes only from the environment, so rotating it is
// an env change. `vite build` refuses to build without it (vite.config.ts); this guards dev and tests.
const SUPABASE_PUBLISHABLE_KEY = readEnv('VITE_SUPABASE_PUBLISHABLE_KEY');
if (!SUPABASE_PUBLISHABLE_KEY) {
  throw new Error(
    'VITE_SUPABASE_PUBLISHABLE_KEY is not set. Put the Supabase publishable key (sb_publishable_…) into ' +
      '.env.local for local runs, or into the hosting environment variables for builds.'
  );
}

export const supabase = createClient<Database>(
  SUPABASE_URL,
  SUPABASE_PUBLISHABLE_KEY,
  {
    auth: {
      storage: getBrowserStorage(),
      storageKey: 'bilim-auth-token',
      persistSession: true,
      autoRefreshToken: true,

      /*
        Маңызды:
        OAuth callback-ты src/pages/AuthCallbackPage.tsx өзі өңдейді.
        Егер detectSessionInUrl true болса, Supabase client code exchange-ті автоматты жасап,
        AuthCallbackPage тағы exchange жасап, PKCE verifier error береді.
      */
      detectSessionInUrl: false,

      flowType: 'pkce',
    },
  }
);
