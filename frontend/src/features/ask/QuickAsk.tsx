import { useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router';

import { Button } from '../../components/Button';
import { TextField } from '../../components/Field';
import { lengthOf, MAX_LENGTH, questions } from './questions';

/** Asks all documents and goes to the page that shows the answer. */
export function QuickAsk({ workspaceId }: { workspaceId: string }) {
  const [text, setText] = useState('');
  const navigate = useNavigate();
  const length = lengthOf(text);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!length || length > MAX_LENGTH) return;
    void questions.ask(workspaceId, { text, language: 'auto', documents: null });
    void navigate(`/w/${workspaceId}/ask`);
  }

  return (
    <form onSubmit={submit} className="flex items-end gap-2">
      <div className="min-w-0 flex-1">
        <TextField
          label="Ask about your documents"
          placeholder="English, हिन्दी or Hinglish"
          autoComplete="off"
          value={text}
          onChange={(event) => setText(event.target.value)}
          error={length > MAX_LENGTH ? `At most ${MAX_LENGTH} characters.` : undefined}
        />
      </div>
      <Button type="submit" variant="primary" disabled={!length || length > MAX_LENGTH}>
        Ask
      </Button>
    </form>
  );
}
