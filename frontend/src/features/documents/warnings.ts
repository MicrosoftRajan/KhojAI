const TEXTS: Record<string, string> = {
  substituted_fonts: 'A font is missing in the PDF, so letters may be wrong, above all in Hindi.',
  unreadable_images: 'A scan or picture on this page could not be read.',
  tables_as_text: 'A table is shown as plain text.',
};

export const warningText = (warning: string) =>
  TEXTS[warning] ?? 'The text of this page may be incomplete.';
