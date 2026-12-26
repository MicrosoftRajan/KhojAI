import { errorText } from '../../api/errorText';
import { Badge } from '../../components/Badge';
import { Button } from '../../components/Button';
import { useToast } from '../../components/toast';
import { useDocumentAction, useIndex, useProcessing, type Document } from './api';
import { statusOf, type Status } from './status';

/** Asks only for what the state of the document needs. */
export function useStatus(document: Document): Status {
  const running = document.status === 'queued' || document.status === 'processing';
  const { data: processing } = useProcessing(document, running);
  const { data: index } = useIndex(document);
  return statusOf(document, processing, index);
}

export function StatusBadge({ status }: { status: Status }) {
  return (
    <Badge tone={status.tone} icon={status.icon} spin={status.spin}>
      {status.label}
    </Badge>
  );
}

type Props = { document: Document; next: NonNullable<Status['next']>; className?: string };

/** The one step that moves a document on, for example "Process again" after a failure. */
export function NextStepButton({ document, next, className }: Props) {
  const action = useDocumentAction(document);
  const toast = useToast();
  return (
    <Button
      className={className}
      busy={action.isPending}
      aria-label={`${next.label}: ${document.display_name}`}
      onClick={() =>
        action.mutate(next.kind, { onError: (error) => toast(errorText(error), 'danger') })
      }
    >
      {next.label}
    </Button>
  );
}
