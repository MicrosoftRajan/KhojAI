import { useOutletContext } from 'react-router';

import type { Workspace } from './api';

/** The workspace of the current page. Only for pages inside `WorkspaceLayout`. */
export const useCurrentWorkspace = () => useOutletContext<Workspace>();
