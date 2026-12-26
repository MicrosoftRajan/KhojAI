import {
  CircleCheck,
  CircleX,
  Clock,
  LoaderCircle,
  SearchX,
  Upload,
  type LucideIcon,
} from 'lucide-react';
import type { ComponentProps } from 'react';

import type { Badge } from '../../components/Badge';
import { clock } from '../../lib/format';
import type { Document, Index, Processing } from './api';

export type Status = {
  label: string;
  tone?: ComponentProps<typeof Badge>['tone'];
  icon: LucideIcon;
  spin?: boolean;
  /** What an editor can do to move the document on. */
  next?: { kind: 'process' | 'index'; label: string };
};

/** One label for the two states of the backend: extraction, then the search index. */
export function statusOf(document: Document, processing?: Processing, index?: Index): Status {
  switch (document.status) {
    case 'uploaded':
      return {
        label: 'Uploaded',
        icon: Upload,
        next: { kind: 'process', label: 'Start processing' },
      };
    case 'queued': {
      const retry = processing?.next_attempt_at;
      return { label: retry ? `Retrying at ${clock(retry)}` : 'Queued', icon: Clock };
    }
    case 'processing': {
      const pages = processing?.pages_total
        ? `, ${processing.pages_done} of ${processing.pages_total} pages`
        : '';
      return { label: `Extracting${pages}`, tone: 'active', icon: LoaderCircle, spin: true };
    }
    case 'failed':
      return {
        label: 'Failed',
        tone: 'danger',
        icon: CircleX,
        next: { kind: 'process', label: 'Process again' },
      };
    case 'completed':
      return indexStatus(index);
    default:
      return { label: document.status, icon: Clock };
  }
}

function indexStatus(index?: Index): Status {
  switch (index?.status) {
    case undefined: // not known yet
      return { label: 'Extracted', icon: CircleCheck };
    case 'queued':
    case 'processing': {
      const retry = index?.next_attempt_at;
      if (retry) return { label: `Indexing, retrying at ${clock(retry)}`, icon: Clock };
      return { label: 'Indexing', tone: 'active', icon: LoaderCircle, spin: true };
    }
    case 'completed':
      return index?.chunk_count
        ? { label: 'Ready', tone: 'success', icon: CircleCheck }
        : { label: 'No searchable text', tone: 'warning', icon: SearchX };
    case 'not_started':
      // Indexing starts by itself, unless search has not been set up on the server.
      return {
        label: 'Not searchable',
        tone: 'warning',
        icon: SearchX,
        next: { kind: 'index', label: 'Index now' },
      };
    default:
      return {
        label: 'Indexing failed',
        tone: 'danger',
        icon: CircleX,
        next: { kind: 'index', label: 'Index again' },
      };
  }
}
