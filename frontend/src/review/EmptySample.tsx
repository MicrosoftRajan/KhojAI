import { FileText, Upload } from 'lucide-react';

import { Button } from '../components/Button';
import { EmptyState } from '../components/EmptyState';
import { Page } from '../components/Page';

export function EmptySample() {
  return (
    <Page title="Empty page">
      <EmptyState
        icon={FileText}
        title="No documents yet"
        action={
          <Button variant="primary">
            <Upload aria-hidden className="size-4" />
            Upload PDF
          </Button>
        }
      >
        Upload a PDF to ask questions about it.
      </EmptyState>
    </Page>
  );
}
