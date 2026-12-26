import {
  CircleCheck,
  CircleX,
  Clock,
  LoaderCircle,
  SearchX,
  Trash2,
  TriangleAlert,
  Upload,
} from 'lucide-react';
import { useState, type ReactNode } from 'react';

import { Badge } from '../components/Badge';
import { Button, IconButton } from '../components/Button';
import { Dialog } from '../components/Dialog';
import { EmptyState } from '../components/EmptyState';
import { SelectField, TextField } from '../components/Field';
import { Notice } from '../components/Notice';
import { Page } from '../components/Page';
import { Progress } from '../components/Progress';
import { Skeleton } from '../components/Skeleton';
import { useToast } from '../components/toast';

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-3 border-t border-border pt-6">
      <h2 className="text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

const Row = ({ children }: { children: ReactNode }) => (
  <div className="flex flex-wrap items-center gap-3">{children}</div>
);

export function ComponentSamples() {
  const toast = useToast();
  const [confirming, setConfirming] = useState(false);
  return (
    <Page
      title="Components"
      actions={
        <Button variant="primary">
          <Upload aria-hidden className="size-4" />
          Upload PDF
        </Button>
      }
    >
      <Section title="Buttons">
        <Row>
          <Button variant="primary">Primary</Button>
          <Button>Secondary</Button>
          <Button variant="ghost">Ghost</Button>
          <Button variant="danger" onClick={() => setConfirming(true)}>
            Delete document
          </Button>
          <Button variant="primary" busy>
            Saving
          </Button>
          <Button disabled>Disabled</Button>
          <IconButton label="Delete" icon={<Trash2 aria-hidden className="size-4" />} />
        </Row>
      </Section>
      <Section title="Fields">
        <div className="grid gap-4 sm:grid-cols-2">
          <TextField label="Workspace name" placeholder="HR policies" hint="Up to 100 characters" />
          <TextField label="Email" type="email" error="Enter a valid email address." />
          <SelectField label="Answer language">
            <option>Same as the question</option>
            <option>English</option>
            <option lang="hi">हिन्दी</option>
            <option>Hinglish</option>
          </SelectField>
          <TextField label="Disabled" disabled defaultValue="Cannot be changed" />
        </div>
      </Section>
      <Section title="Status">
        <Row>
          <Badge>Uploaded</Badge>
          <Badge icon={Clock}>Queued</Badge>
          <Badge tone="active" icon={LoaderCircle} spin>
            Extracting, 12 of 40 pages
          </Badge>
          <Badge tone="success" icon={CircleCheck}>
            Ready
          </Badge>
          <Badge tone="warning" icon={TriangleAlert}>
            No searchable text
          </Badge>
          <Badge tone="danger" icon={CircleX}>
            Failed
          </Badge>
        </Row>
        <div className="max-w-sm">
          <Progress label="Upload of sample.pdf" value={45} max={100} />
        </div>
      </Section>
      <Section title="Messages">
        <Notice title="Answers are not saved">They are gone after you reload the page.</Notice>
        <Notice tone="warning" title="Your documents disagree">
          Compare the sources of both statements.
        </Notice>
        <Notice
          tone="danger"
          title="Could not answer right now"
          action={<Button>Try again</Button>}
        >
          This does not mean that your documents lack the answer.
        </Notice>
        <Row>
          <Button onClick={() => toast('Workspace renamed')}>Show confirmation</Button>
          <Button onClick={() => toast('The document could not be deleted', 'danger')}>
            Show error
          </Button>
        </Row>
      </Section>
      <Section title="Loading and empty">
        <Skeleton label="Loading documents" />
        <EmptyState icon={SearchX} title="Nothing found">
          The filter covers loaded documents only.
        </EmptyState>
      </Section>
      {confirming && (
        <Dialog
          title="Delete document?"
          onClose={() => setConfirming(false)}
          footer={
            <>
              <Button onClick={() => setConfirming(false)}>Cancel</Button>
              <Button variant="danger" onClick={() => setConfirming(false)}>
                Delete
              </Button>
            </>
          }
        >
          <p>“Sample policy.pdf” and its extracted text will be deleted. This cannot be undone.</p>
        </Dialog>
      )}
    </Page>
  );
}
