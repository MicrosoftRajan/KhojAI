import { Button } from '../components/Button';
import { Notice } from '../components/Notice';
import { Page } from '../components/Page';
import { Main } from '../components/Main';

/** Shown when rendering fails. Never shows the error itself. */
export function ErrorPage() {
  return (
    <Main>
      <Page title="Something went wrong">
        <Notice
          tone="danger"
          title="This page could not be shown"
          action={<Button onClick={() => window.location.reload()}>Reload</Button>}
        >
          Your documents are not affected.
        </Notice>
      </Page>
    </Main>
  );
}
