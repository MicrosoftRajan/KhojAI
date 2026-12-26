/** `lang` for a text of unknown language, so that a screen reader uses the right voice. Hinglish in
 * Latin letters cannot be told from English. */
export function langOf(text: string): 'hi' | undefined {
  const count = (letters: RegExp) => text.match(letters)?.length ?? 0;
  return count(/\p{Script=Devanagari}/gu) > count(/\p{Script=Latin}/gu) ? 'hi' : undefined;
}
