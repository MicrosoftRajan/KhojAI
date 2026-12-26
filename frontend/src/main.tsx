import { QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter } from 'react-router';
import { RouterProvider } from 'react-router/dom';

import { createQueryClient } from './api/queryClient';
import { routes } from './app/routes';
import { session } from './auth/session';
import { ToastProvider } from './components/ToastProvider';
import { focusClickedButtons } from './lib/focus';
import './styles/index.css';

const root = document.getElementById('root');
if (!root) throw new Error('no #root element');

// A page from the back/forward cache may belong to somebody who has signed out since.
window.addEventListener('pageshow', (event) => {
  if (event.persisted) window.location.reload();
});
focusClickedButtons();
void session.start();

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={createQueryClient()}>
      <ToastProvider>
        <RouterProvider router={createBrowserRouter(routes)} />
      </ToastProvider>
    </QueryClientProvider>
  </StrictMode>,
);
