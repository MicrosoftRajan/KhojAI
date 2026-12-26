import { ESLint } from 'eslint';
import { expect, test } from 'vitest';

// The rules are a security control, so check that they really catch something.
test.each([
  [
    'export const A = () => <p dangerouslySetInnerHTML={{ __html: "x" }} />;',
    'no-restricted-syntax',
  ],
  ['export const a = { dangerouslySetInnerHTML: { __html: "x" } };', 'no-restricted-syntax'],
  ['document.body.innerHTML = "x";', 'no-restricted-syntax'],
  ['document.body.insertAdjacentHTML("beforeend", "x");', 'no-restricted-syntax'],
  ['eval("1");', 'no-eval'],
  ['console.log("token");', 'no-console'],
  ['import "../../tests/setup";', 'no-restricted-imports'],
])(
  'refuses %s',
  async (code, rule) => {
    const [result] = await new ESLint().lintText(code, { filePath: 'src/app/probe.tsx' });
    expect(result!.messages.map((m) => m.ruleId)).toContain(rule);
  },
  20_000,
);
