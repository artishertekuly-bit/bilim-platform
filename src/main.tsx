import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';

import App from './App.tsx';
import { ThemeProvider } from './components/theme/ThemeProvider';
import { AppErrorBoundary } from './components/AppErrorBoundary';
import { isNativePlatform } from './lib/native';
import './index.css';

// Android app: turns on the status-bar / gesture-bar inset rules in index.css (html.cap-native).
if (isNativePlatform()) {
  document.documentElement.classList.add('cap-native');
}

const rootElement = document.getElementById('root');

if (!rootElement) {
  throw new Error('Root element табылмады. index.html ішінде <div id="root"></div> болуы керек.');
}

createRoot(rootElement).render(
  <StrictMode>
    <AppErrorBoundary>
      <ThemeProvider defaultTheme="system" storageKey="bilim-theme">
        <App />
      </ThemeProvider>
    </AppErrorBoundary>
  </StrictMode>
);
