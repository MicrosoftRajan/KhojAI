import type { RouteObject } from 'react-router';

import { LoginPage } from '../auth/LoginPage';
import { RegisterPage } from '../auth/RegisterPage';
import { SignedIn, SignedOut } from '../auth/SessionGate';
import { AskPage } from '../features/ask/AskPage';
import { DocumentPage } from '../features/documents/DocumentPage';
import { DocumentsPage } from '../features/documents/DocumentsPage';
import { OverviewPage } from '../features/documents/OverviewPage';
import { HomePage } from '../features/workspaces/HomePage';
import { SettingsPage } from '../features/workspaces/SettingsPage';
import { WorkspaceLayout } from '../features/workspaces/WorkspaceLayout';
import { ErrorPage } from './ErrorPage';
import { NotFoundPage } from './NotFoundPage';

// The design review pages have sample text, so the production build must not contain them:
// scripts/check-build.mjs looks for them.
const review: RouteObject[] =
  import.meta.env.DEV || import.meta.env.MODE === 'review'
    ? [{ path: 'review/*', lazy: () => import('../review/ReviewApp') }]
    : [];

export const routes: RouteObject[] = [
  {
    errorElement: <ErrorPage />,
    children: [
      {
        element: <SignedOut />,
        children: [
          { path: 'login', element: <LoginPage /> },
          { path: 'register', element: <RegisterPage /> },
        ],
      },
      {
        element: <SignedIn />,
        children: [
          { index: true, element: <HomePage /> },
          {
            path: 'w/:workspaceId',
            element: <WorkspaceLayout />,
            children: [
              { index: true, element: <OverviewPage /> },
              { path: 'documents', element: <DocumentsPage /> },
              { path: 'documents/:documentId', element: <DocumentPage /> },
              { path: 'ask', element: <AskPage /> },
              { path: 'settings', element: <SettingsPage /> },
            ],
          },
        ],
      },
      ...review,
      { path: '*', element: <NotFoundPage /> },
    ],
  },
];
