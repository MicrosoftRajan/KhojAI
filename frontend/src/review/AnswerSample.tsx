import { useState } from 'react';

import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { ContextPanel } from '../components/ContextPanel';
import { Evidence } from '../components/Evidence';
import { Page } from '../components/Page';

/** Typography and layout of an answer. The source panel is built in milestone F5. */
export function AnswerSample() {
  const [open, setOpen] = useState(false);
  return (
    <div className="flex h-full">
      <div className="min-w-0 flex-1 overflow-y-auto">
        <Page title="Answer layout">
          <section className="space-y-3">
            <Badge tone="active">AI answer</Badge>
            <p className="prose-answer">
              The casual leave limit is 12 days per calendar year. Unused days are not carried over
              to the next year.
            </p>
            <p lang="hi" className="prose-answer">
              एक कैलेंडर वर्ष में आकस्मिक अवकाश की सीमा 12 दिन है। शेष अवकाश अगले वर्ष में नहीं जोड़ा जाता और इसके
              लिए विभागाध्यक्ष की पूर्व स्वीकृति आवश्यक है।
            </p>
            <p lang="hi-Latn" className="prose-answer">
              Ek saal mein 12 din ki casual leave milti hai. Bachi hui chhutti agle saal mein nahi
              judti.
            </p>
          </section>
          <section className="max-w-prose space-y-3">
            <h2 className="text-base font-semibold">Sources</h2>
            <Evidence>Casual leave limit is 12 days per calendar year.</Evidence>
            <Evidence>आकस्मिक अवकाश की सीमा प्रति वर्ष 12 दिन है।</Evidence>
            <Button onClick={() => setOpen(true)}>Open source panel</Button>
          </section>
        </Page>
      </div>
      {open && (
        <ContextPanel title="Sample policy.pdf" onClose={() => setOpen(false)}>
          <div className="space-y-4">
            <Badge>Extracted text, not the original page</Badge>
            <h3 className="text-base font-semibold">3. Casual leave</h3>
            <Evidence>Casual leave limit is 12 days per calendar year.</Evidence>
            <p>Leave must be approved in advance by the head of department.</p>
          </div>
        </ContextPanel>
      )}
    </div>
  );
}
