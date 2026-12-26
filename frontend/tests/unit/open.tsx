import { QueryClientProvider } from '@tanstack/react-query';
import { render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';

import { createQueryClient } from '../../src/api/queryClient';
import { routes } from '../../src/app/routes';
import { session } from '../../src/auth/session';
import { ToastProvider } from '../../src/components/ToastProvider';

/** The whole app at one address, as after a page load. */
export async function open(path: string) {
  await session.start();
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const client = createQueryClient(1);
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
  return { router, client, user: userEvent.setup() };
}
