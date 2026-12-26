import { errorText } from '../../api/errorText';
import { ApiError } from '../../api/http';

export type Failure = { title: string; text?: string; canRetry: boolean };

/** Why there is no reply. Nothing here may read like "your documents do not say". */
export function failureOf(error: unknown, chosenDocuments: boolean): Failure {
  const notAboutDocuments = 'This says nothing about what is in your documents.';
  if (error instanceof DOMException && error.name === 'TimeoutError') {
    return { title: 'This took too long', text: notAboutDocuments, canRetry: true };
  }
  if (!(error instanceof ApiError)) return { title: errorText(error), canRetry: true };
  if (error.status === 429) {
    // The API does not say which of the limits was reached.
    return {
      title: 'Question limit reached',
      text: 'You have asked too many questions, or this workspace has used up its daily amount.',
      canRetry: true,
    };
  }
  if (error.status === 404) {
    return {
      title: chosenDocuments
        ? 'A chosen document does not exist any more'
        : 'You have no access to this workspace any more',
      text: chosenDocuments ? 'Choose the documents again.' : undefined,
      canRetry: false,
    };
  }
  if (error.code === 'question_too_long') {
    return { title: 'The question is too long', text: 'Please shorten it.', canRetry: false };
  }
  if (error.code === 'question_empty') {
    return { title: 'The question has no words', canRetry: false };
  }
  if (error.status >= 500 || error.code === 'unexpected_reply') {
    return { title: 'Could not answer right now', text: notAboutDocuments, canRetry: true };
  }
  return { title: errorText(error), canRetry: error.status === 0 };
}
