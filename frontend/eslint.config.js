import hooks from 'eslint-plugin-react-hooks';
import tseslint from 'typescript-eslint';

const HTML = 'Text from documents and answers is untrusted. Render it as a React text node.';

export default tseslint.config(
  { ignores: ['dist*/**', 'test-results/**', 'playwright-report/**'] },
  tseslint.configs.recommended,
  hooks.configs.flat.recommended,
  // Playwright's `use` is not a React hook.
  { files: ['tests/e2e*/**'], rules: { 'react-hooks/rules-of-hooks': 'off' } },
  {
    files: ['src/**/*.{ts,tsx}'],
    rules: {
      'no-console': 'error',
      'no-eval': 'error',
      'no-implied-eval': 'error',
      'no-new-func': 'error',
      'no-restricted-imports': [
        'error',
        { patterns: [{ group: ['**/tests/**'], message: 'Test data must not reach the app.' }] },
      ],
      'no-restricted-syntax': [
        'error',
        { selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']", message: HTML },
        { selector: "Property[key.name='dangerouslySetInnerHTML']", message: HTML },
        { selector: 'MemberExpression[property.name=/^(inner|outer)HTML$/]', message: HTML },
        { selector: "MemberExpression[property.name='insertAdjacentHTML']", message: HTML },
      ],
    },
  },
);
