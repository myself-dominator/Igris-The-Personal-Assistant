// Must stay the first import: fills in crypto.randomUUID before any module uses it.
import './lib/polyfills';
import './lib/migrate-local-storage';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router';
import { ErrorBoundary } from './components/ErrorBoundary';
import App from './App';
import { initApiBase, isTauri } from './lib/api';
import './index.css';

function applyTheme() {
  document.documentElement.classList.add('dark');
  document.documentElement.classList.remove('light');
}

applyTheme();

const root = document.getElementById('root')!;
if (!isTauri() && !import.meta.env.DEV) {
  root.textContent = 'Open Igris Desktop from your application menu.';
} else {
  void initApiBase().finally(() => createRoot(root).render(
    <StrictMode>
      <ErrorBoundary>
        <BrowserRouter>
          <App />
        </BrowserRouter>
      </ErrorBoundary>
    </StrictMode>,
  ));
}
