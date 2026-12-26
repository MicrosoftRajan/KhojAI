/** Replies of `POST /chat/ask` in the shapes that backend/tests/integration/test_ask.py checks. */
const uuid = (n: number) => `00000000-0000-4000-9000-${String(n).padStart(12, '0')}`;

export const citation = (id: number, change: object = {}) => ({
  id,
  document_id: uuid(id),
  document_name: 'Leave policy 2024.pdf',
  page_start: 4,
  page_end: 4,
  chunk_id: uuid(100 + id),
  element_id: uuid(200 + id),
  section: ['3. Casual leave'],
  quote: 'Casual leave limit is 12 days',
  page_warnings: [],
  ...change,
});

export const answered = (change: object = {}) => ({
  answer: 'The limit is 12 days.',
  segments: [{ text: 'The limit is 12 days.', citations: [1] }],
  language: 'en',
  abstained: false,
  reason: null,
  conflict: false,
  incomplete: false,
  citations: [citation(1)],
  documents_not_searched: [],
  ...change,
});

export const abstained = (reason: string, change: object = {}) =>
  answered({
    answer: 'The uploaded documents do not contain sufficient information to answer this question.',
    segments: [],
    citations: [],
    abstained: true,
    reason,
    ...change,
  });

export const conflict = () =>
  answered({
    answer: 'The limit is 12 days.\nThe limit is 15 days.',
    segments: [
      { text: 'The limit is 12 days.', citations: [1] },
      { text: 'The limit is 15 days.', citations: [2] },
    ],
    conflict: true,
    incomplete: true,
    citations: [
      citation(1),
      citation(2, {
        document_name: 'यात्रा और अवकाश नियम.pdf',
        page_start: 2,
        page_end: 3,
        quote: 'आकस्मिक अवकाश की सीमा 15 दिन है',
        page_warnings: ['substituted_fonts'],
      }),
    ],
  });
