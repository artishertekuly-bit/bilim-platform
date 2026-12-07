// Android app shell (Capacitor, Local Bundle Mode). Everything here is a no-op on the web build:
// `isNativePlatform()` is false there and the web keeps window.localStorage and https redirect URLs.
import { Capacitor } from '@capacitor/core';
import { Browser } from '@capacitor/browser';
import { Preferences } from '@capacitor/preferences';
import type { SupportedStorage } from '@supabase/supabase-js';

/** Custom URL scheme registered in android/app/src/main/AndroidManifest.xml (host "auth"). */
export const NATIVE_AUTH_SCHEME = 'bilim';
export const NATIVE_AUTH_HOST = 'auth';

/** In-app paths that an auth email or OAuth provider may return to. */
export type AuthReturnPath = '/auth/callback' | '/update-password' | '/verify-email';

/** bilim://auth/<segment> ↔ in-app route. */
const NATIVE_RETURN_SEGMENTS: Record<string, AuthReturnPath> = {
  callback: '/auth/callback',
  'update-password': '/update-password',
  'verify-email': '/verify-email',
};

export function isNativePlatform(): boolean {
  try {
    return Capacitor.isNativePlatform();
  } catch {
    return false;
  }
}

/** The URL Supabase sends the user back to: https://<site>/<path> on the web, bilim://auth/<segment> in the app. */
export function authRedirectUrl(path: AuthReturnPath, native = isNativePlatform()): string {
  if (native) {
    const segment = path === '/auth/callback' ? 'callback' : path.slice(1);
    return `${NATIVE_AUTH_SCHEME}://${NATIVE_AUTH_HOST}/${segment}`;
  }

  return `${window.location.origin}${path}`;
}

export interface NativeAuthLink {
  /** In-app route to open (React Router path). */
  path: AuthReturnPath;
  /** Query string including "?", or "". */
  search: string;
  /** Hash including "#", or "". */
  hash: string;
  /** PKCE authorization code, when present. */
  code: string | null;
  /** Implicit-flow tokens (legacy links), when both are present in the hash or query. */
  accessToken: string | null;
  refreshToken: string | null;
  /** Provider / Supabase error text, when the link reports one. */
  error: string | null;
}

/**
 * Parses bilim://auth/<segment>?…#… without `new URL()`: older Android WebViews parse non-special schemes
 * differently (empty host, "//auth/…" path), so the parts are taken with one strict pattern instead.
 * Returns null for any other URL, so foreign deep links are ignored.
 */
export function parseNativeAuthLink(rawUrl: string): NativeAuthLink | null {
  const match = /^bilim:\/\/auth\/([a-z-]+)\/?(\?[^#]*)?(#.*)?$/i.exec(String(rawUrl ?? '').trim());
  if (!match) return null;

  const path = NATIVE_RETURN_SEGMENTS[match[1].toLowerCase()];
  if (!path) return null;

  const search = match[2] && match[2] !== '?' ? match[2] : '';
  const hash = match[3] && match[3] !== '#' ? match[3] : '';
  const query = new URLSearchParams(search);
  const fragment = new URLSearchParams(hash.replace(/^#/, ''));
  const pick = (name: string) => query.get(name) || fragment.get(name) || null;

  return {
    path,
    search,
    hash,
    code: query.get('code') || null,
    accessToken: pick('access_token'),
    refreshToken: pick('refresh_token'),
    error: pick('error_description') || pick('error'),
  };
}

function getBrowserStorage(): Storage | undefined {
  if (typeof window === 'undefined') return undefined;
  try {
    return window.localStorage;
  } catch {
    return undefined;
  }
}

/**
 * Session storage for the Supabase client. Native: @capacitor/preferences (Android SharedPreferences), which
 * the OS does not evict like WebView storage. Web: window.localStorage, exactly as before.
 */
export function createAuthStorage(native = isNativePlatform()): SupportedStorage | undefined {
  if (!native) return getBrowserStorage();

  return {
    getItem: async (key) => (await Preferences.get({ key })).value,
    setItem: async (key, value) => {
      await Preferences.set({ key, value });
    },
    removeItem: async (key) => {
      await Preferences.remove({ key });
    },
  };
}

/** Opens a URL in the in-app browser tab (Chrome Custom Tab), so the user never leaves the app. */
export async function openInAppBrowser(url: string): Promise<void> {
  await Browser.open({ url });
}

export async function closeInAppBrowser(): Promise<void> {
  try {
    await Browser.close();
  } catch {
    // Nothing open, or the tab was already dismissed by the return intent.
  }
}

/** http(s) link to another origin (opened in the in-app browser instead of replacing the app's WebView). */
export function isExternalHttpUrl(href: string, appOrigin: string): boolean {
  try {
    const url = new URL(href, appOrigin);
    return (url.protocol === 'https:' || url.protocol === 'http:') && url.origin !== appOrigin;
  } catch {
    return false;
  }
}
