import { errorText } from '../../api/errorText';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { useToast } from '../../components/toast';
import { useDocumentAction, type Document } from './api';

type Props = { document: Document; onClose: () => void; onDeleted?: () => void };

export function DeleteDocumentDialog({ document, onClose, onDeleted }: Props) {
  const action = useDocumentAction(document);
  const toast = useToast();
  return (
    <ConfirmDialog
      title="Delete document?"
      confirm="Delete"
      busy={action.isPending}
      onClose={onClose}
      onConfirm={() =>
        action.mutateAsync('delete').then(
          () => {
            toast('Document deleted');
            onClose();
            onDeleted?.();
          },
          (error: unknown) => {
            toast(errorText(error), 'danger');
            onClose();
          },
        )
      }
    >
      <p>
        “{document.display_name}” and its extracted text will be deleted for everyone in this
        workspace. This cannot be undone.
      </p>
    </ConfirmDialog>
  );
}
