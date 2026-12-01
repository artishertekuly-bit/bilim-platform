import { defineConfig, loadEnv, type Plugin } from 'vite';
import react from '@vitejs/plugin-react-swc';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

/**
 * Security audit C1: the Supabase key comes only from the environment. A build without it, or with a legacy
 * JWT key (`eyJ…`, disabled after the rotation), fails here, so the hosting keeps serving the last good deploy
 * instead of publishing a site that cannot reach Supabase.
 */
function requireSupabaseKey(): Plugin {
  return {
    name: 'bilim-require-supabase-key',
    apply: 'build',
    configResolved(config) {
      const envDir = typeof config.envDir === 'string' ? config.envDir : process.cwd();
      const env = { ...loadEnv(config.mode, envDir, 'VITE_'), ...process.env };
      const key = (env.VITE_SUPABASE_PUBLISHABLE_KEY ?? '').trim();
      if (!key) {
        throw new Error('VITE_SUPABASE_PUBLISHABLE_KEY is not set: the build needs the Supabase publishable key.');
      }
      if (key.startsWith('eyJ')) {
        throw new Error(
          'VITE_SUPABASE_PUBLISHABLE_KEY holds a legacy JWT key. Use the sb_publishable_… key from Supabase.'
        );
      }
    },
  };
}

function manualChunks(id: string) {
  const normalizedId = id.split(path.sep).join('/');

  if (!normalizedId.includes('/node_modules/')) {
    return undefined;
  }

  if (
    normalizedId.includes('/react/') ||
    normalizedId.includes('/react-dom/') ||
    normalizedId.includes('/scheduler/')
  ) {
    return 'vendor-react';
  }

  if (
    normalizedId.includes('/react-router/') ||
    normalizedId.includes('/react-router-dom/') ||
    normalizedId.includes('/@remix-run/')
  ) {
    return 'vendor-router';
  }

  if (
    normalizedId.includes('/@tanstack/react-query/') ||
    normalizedId.includes('/@tanstack/query-core/')
  ) {
    return 'vendor-query';
  }

  if (
    normalizedId.includes('/@supabase/') ||
    normalizedId.includes('/@gotrue/') ||
    normalizedId.includes('/@realtime/') ||
    normalizedId.includes('/@postgrest/') ||
    normalizedId.includes('/@storage/')
  ) {
    return 'vendor-supabase';
  }

  if (
    normalizedId.includes('/@radix-ui/') ||
    normalizedId.includes('/class-variance-authority/') ||
    normalizedId.includes('/tailwind-merge/') ||
    normalizedId.includes('/clsx/')
  ) {
    return 'vendor-ui';
  }

  if (normalizedId.includes('/lucide-react/')) {
    return 'vendor-icons';
  }

  return undefined;
}

export default defineConfig({
  server: {
    host: true,
    port: 8080,
    hmr: {
      overlay: false,
    },
  },
  plugins: [react(), requireSupabaseKey()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
    dedupe: [
      'react',
      'react-dom',
      'react/jsx-runtime',
      'react/jsx-dev-runtime',
      '@tanstack/react-query',
      '@tanstack/query-core',
    ],
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks,
      },
    },
  },
});