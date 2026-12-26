import { useSearchParams } from 'react-router';

import { Button } from '../../components/Button';
import { Notice } from '../../components/Notice';
import { usePageText, useProblemPages, type Document } from './api';
import { PageView } from './PageView';

type Props = {
  document: Document;
  /** Changes with every finished extraction. */
  version: string;
  hasProblems: boolean;
};

/** The extracted text, page by page. The page is in the address, so "back" works. */
export function PageReader({ document, version, hasProblems }: Props) {
  const [params, setParams] = useSearchParams();
  const total = document.page_count ?? 1;
  const wanted = Number(params.get('page'));
  const page = Number.isInteger(wanted) && wanted >= 1 && wanted <= total ? wanted : 1;
  const text = usePageText(document, version, page);
  const { data: problems } = useProblemPages(document, version, hasProblems);
  const go = (to: number) => setParams({ page: String(to) }, { preventScrollReset: true });

  return (
    <div className="space-y-4">
      {problems && problems.length > 0 && (
        <Notice tone="warning" title="Text of these pages may be wrong or missing">
          <ul className="flex max-h-40 flex-wrap gap-2 overflow-y-auto pt-1">
            {problems.map(({ page_number }) => (
              <li key={page_number}>
                <Button onClick={() => go(page_number)}>Page {page_number}</Button>
              </li>
            ))}
          </ul>
        </Notice>
      )}
      <PageView page={page} total={total} onPage={go} text={text} />
    </div>
  );
}
