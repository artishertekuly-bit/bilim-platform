// @vitest-environment jsdom
// Android app shell (Capacitor): auth return links, redirect URLs and storage. On the web nothing changes.
import { describe, expect, it } from 'vitest';

import { authRedirectUrl, createAuthStorage, isExternalHttpUrl, isNativePlatform, parseNativeAuthLink } from './native';

describe('native shell', () => {
  it('is not native in the browser build', () => {
    expect(isNativePlatform()).toBe(false);
  });

  it('builds web and app redirect URLs', () => {
    expect(authRedirectUrl('/auth/callback', false)).toBe(`${window.location.origin}/auth/callback`);
    expect(authRedirectUrl('/update-password', false)).toBe(`${window.location.origin}/update-password`);
    expect(authRedirectUrl('/auth/callback', true)).toBe('bilim://auth/callback');
    expect(authRedirectUrl('/update-password', true)).toBe('bilim://auth/update-password');
    expect(authRedirectUrl('/verify-email', true)).toBe('bilim://auth/verify-email');
    // The default follows the platform: the web keeps its https URLs.
    expect(authRedirectUrl('/auth/callback')).toBe(`${window.location.origin}/auth/callback`);
  });

  it('parses the PKCE callback link', () => {
    const link = parseNativeAuthLink('bilim://auth/callback?code=abc-123&state=x');
    expect(link).toMatchObject({ path: '/auth/callback', search: '?code=abc-123&state=x', hash: '', code: 'abc-123' });
    expect(link?.error).toBeNull();
  });

  it('parses implicit tokens, errors and the other return paths', () => {
    expect(parseNativeAuthLink('bilim://auth/callback#access_token=a&refresh_token=r')).toMatchObject({
      accessToken: 'a',
      refreshToken: 'r',
      code: null,
    });
    expect(parseNativeAuthLink('bilim://auth/callback?error=access_denied&error_description=Denied')?.error).toBe(
      'Denied',
    );
    expect(parseNativeAuthLink('bilim://auth/update-password?code=r1')).toMatchObject({
      path: '/update-password',
      code: 'r1',
    });
    expect(parseNativeAuthLink('bilim://auth/verify-email/')?.path).toBe('/verify-email');
  });

  it('ignores foreign and malformed links', () => {
    expect(parseNativeAuthLink('https://evil.example/auth/callback?code=1')).toBeNull();
    expect(parseNativeAuthLink('bilim://other/callback?code=1')).toBeNull();
    expect(parseNativeAuthLink('bilim://auth/dashboard')).toBeNull();
    expect(parseNativeAuthLink('bilim://auth/callback/../admin')).toBeNull();
    expect(parseNativeAuthLink('')).toBeNull();
  });

  it('tells external http(s) links from in-app ones', () => {
    const origin = 'https://localhost';
    expect(isExternalHttpUrl('https://example.com/a', origin)).toBe(true);
    expect(isExternalHttpUrl('/lessons/1', origin)).toBe(false);
    expect(isExternalHttpUrl('https://localhost/tutor', origin)).toBe(false);
    expect(isExternalHttpUrl('mailto:a@b.kz', origin)).toBe(false);
  });

  it('keeps window.localStorage as the web session storage', () => {
    expect(createAuthStorage(false)).toBe(window.localStorage);
    const nativeStorage = createAuthStorage(true);
    expect(nativeStorage).not.toBe(window.localStorage);
    expect(typeof nativeStorage?.getItem).toBe('function');
  });
});
