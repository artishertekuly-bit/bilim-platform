import type { CapacitorConfig } from '@capacitor/cli';

/**
 * Android app shell (Local Bundle Mode): the WebView always loads the bundled `dist/` assets from
 * https://localhost. There is deliberately no `server.url` here — a remote URL would turn the app into a
 * website viewer and send sign-in back out to Chrome.
 *
 * Do NOT enable `plugins.CapacitorHttp` — the global fetch/XHR patch buffers responses and breaks the
 * streaming (SSE) answers of the Tutor and Examiner dialogs.
 */
const config: CapacitorConfig = {
  appId: 'kz.bilimcorp.app',
  appName: 'Bilim',
  webDir: 'dist',
  server: {
    // Origin is https://localhost: secure context (crypto.subtle for PKCE, WebGL, storage) and a stable
    // origin the backend CORS list can allow.
    androidScheme: 'https',
  },
  plugins: {
    // Android 15+ always draws edge-to-edge. `native`: on WebView >= 140 the page (viewport-fit=cover) gets
    // correct env(safe-area-inset-*) values; on older WebViews Capacitor pads the WebView and env() is 0px.
    // The CSS in src/index.css (html.cap-native) uses env() only, so both cases come out right.
    SystemBars: {
      insetsHandling: 'native',
      initialViewportFitValueHint: 'cover',
      style: 'LIGHT',
    },
    SplashScreen: {
      launchShowDuration: 600,
      launchAutoHide: true,
      backgroundColor: '#F6F5F2',
      showSpinner: false,
    },
  },
};

export default config;
