// Android app shell glue (Capacitor). Renders nothing and does nothing on the web build.
//  - bilim://auth/… return links: close the in-app browser tab, finish the sign-in, route inside the app.
//  - Android back button: closes an open dialog, else goes back in React Router history, else minimizes.
//  - External http(s) links open in an in-app browser tab instead of replacing the app's WebView.
//  - Supabase token refresh pauses in the background and resumes when the app returns.
//  - Status bar icons follow the light/dark theme.
import { useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { App as CapacitorApp } from '@capacitor/app';
import { SystemBars, SystemBarsStyle, type PluginListenerHandle } from '@capacitor/core';

import { supabase } from '@/integrations/supabase/client';
import {
  closeInAppBrowser,
  isExternalHttpUrl,
  isNativePlatform,
  openInAppBrowser,
  parseNativeAuthLink,
  type NativeAuthLink,
} from '@/lib/native';

/** Screens where Back leaves the app (minimizes) instead of navigating. */
const ROOT_PATHS = new Set(['/', '/dashboard', '/login', '/welcome']);

/** Open Radix layers (dialog, alert dialog, sheet, drawer, popover/select/menu) that Back should close first. */
const OPEN_LAYER_SELECTOR = [
  '[role="dialog"][data-state="open"]',
  '[role="alertdialog"][data-state="open"]',
  '[data-radix-popper-content-wrapper]',
].join(',');

type AppNavigate = (to: string, options?: { replace?: boolean }) => void;

const handledLinks = new Set<string>();

async function startSessionFromLink(link: NativeAuthLink): Promise<boolean> {
  if (link.code) {
    const { error } = await supabase.auth.exchangeCodeForSession(link.code);
    return !error;
  }

  if (link.accessToken && link.refreshToken) {
    const { error } = await supabase.auth.setSession({
      access_token: link.accessToken,
      refresh_token: link.refreshToken,
    });
    return !error;
  }

  return false;
}

async function handleNativeAuthUrl(rawUrl: string, navigate: AppNavigate): Promise<boolean> {
  const link = parseNativeAuthLink(rawUrl);
  if (!link || handledLinks.has(rawUrl)) return false;
  handledLinks.add(rawUrl);

  await closeInAppBrowser();

  if (link.path === '/auth/callback') {
    // AuthCallbackPage exchanges the PKCE code (same as the web flow), claims the role and routes on.
    if (link.accessToken && link.refreshToken && !link.code) {
      await startSessionFromLink(link);
      navigate('/auth/callback', { replace: true });
      return true;
    }

    navigate(`/auth/callback${link.search}${link.hash}`, { replace: true });
    return true;
  }

  if (link.path === '/update-password') {
    // Recovery: the session from the link lets NewPasswordPage set the new password; without it the page
    // shows its "link expired" state.
    if (!link.error) {
      try {
        await startSessionFromLink(link);
      } catch (error) {
        console.warn('[native] recovery link', error);
      }
    }

    navigate('/update-password', { replace: true });
    return true;
  }

  // /verify-email: a confirmation link that carries a session signs the user in; otherwise the code step.
  let signedIn = false;
  if (!link.error) {
    try {
      signedIn = await startSessionFromLink(link);
    } catch (error) {
      console.warn('[native] confirmation link', error);
    }
  }

  navigate(signedIn ? '/dashboard' : '/verify-email', { replace: true });
  return true;
}

function handleBackButton(navigate: AppNavigate) {
  if (document.querySelector(OPEN_LAYER_SELECTOR)) {
    // Radix layers close on Escape (listened for on the document).
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    return;
  }

  const { pathname } = window.location;
  if (ROOT_PATHS.has(pathname)) {
    void CapacitorApp.minimizeApp();
    return;
  }

  // BrowserRouter keeps the entry index in history.state.idx; 0 means nothing in-app to go back to.
  const index = (window.history.state as { idx?: number } | null)?.idx ?? 0;
  if (index > 0) {
    window.history.back();
    return;
  }

  // Opened straight on an inner screen (e.g. from a link): Back goes to the home screen, not out of the app.
  navigate('/', { replace: true });
}

function handleExternalLinkClick(event: MouseEvent) {
  if (event.defaultPrevented || event.button !== 0) return;

  const target = event.target as Element | null;
  const anchor = target?.closest?.('a[href]') as HTMLAnchorElement | null;
  if (!anchor || anchor.hasAttribute('download')) return;
  if (!isExternalHttpUrl(anchor.href, window.location.origin)) return;

  event.preventDefault();
  void openInAppBrowser(anchor.href);
}

function syncSystemBarsWithTheme() {
  const dark = document.documentElement.classList.contains('dark');
  void SystemBars.setStyle({ style: dark ? SystemBarsStyle.Dark : SystemBarsStyle.Light }).catch(() => undefined);
}

export default function NativeBridge() {
  const routerNavigate = useNavigate();
  // useNavigate() changes identity on every route change; the native listeners stay registered once.
  const navigateRef = useRef(routerNavigate);
  navigateRef.current = routerNavigate;

  useEffect(() => {
    if (!isNativePlatform()) return undefined;

    const navigate: AppNavigate = (to, options) => navigateRef.current(to, options);

    let disposed = false;
    const handles: Promise<PluginListenerHandle>[] = [
      CapacitorApp.addListener('appUrlOpen', ({ url }) => {
        void handleNativeAuthUrl(url, navigate);
      }),
      CapacitorApp.addListener('backButton', () => handleBackButton(navigate)),
      CapacitorApp.addListener('appStateChange', ({ isActive }) => {
        if (isActive) void supabase.auth.startAutoRefresh();
        else void supabase.auth.stopAutoRefresh();
      }),
    ];

    // Cold start from a return link (the app was closed while the sign-in tab was open).
    void CapacitorApp.getLaunchUrl()
      .then((launch) => {
        if (!disposed && launch?.url) void handleNativeAuthUrl(launch.url, navigate);
      })
      .catch(() => undefined);

    document.addEventListener('click', handleExternalLinkClick);

    syncSystemBarsWithTheme();
    const themeObserver = new MutationObserver(syncSystemBarsWithTheme);
    themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

    return () => {
      disposed = true;
      document.removeEventListener('click', handleExternalLinkClick);
      themeObserver.disconnect();
      handles.forEach((handle) => void handle.then((h) => h.remove()));
    };
  }, []);

  return null;
}
