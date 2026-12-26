import { Link } from 'react-router';

import { Page } from '../components/Page';
import { Main } from '../components/Main';

export function NotFoundPage() {
  return (
    <Main>
      <Page title="Page not found">
        <p>This page does not exist, or you do not have access to it.</p>
        <Link to="/" className="font-medium text-accent-text underline">
          Go to the start page
        </Link>
      </Page>
    </Main>
  );
}
