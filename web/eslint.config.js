import js from '@eslint/js';
import reactHooks from 'eslint-plugin-react-hooks';
import globals from 'globals';

// No eslint-plugin-react: it does not support ESLint 10, and ESLint 10's own scope analysis already counts a
// component used only in JSX as used (no-unused-vars), which is what that plugin was mostly needed for.
export default [
  // bench/ is not part of the app.
  { ignores: ['dist/', 'bench/'] },
  js.configs.recommended,
  {
    files: ['**/*.{js,jsx}'],
    languageOptions: {
      ecmaVersion: 'latest',
      sourceType: 'module',
      globals: { ...globals.browser },
      parserOptions: { ecmaFeatures: { jsx: true } },
    },
    plugins: { 'react-hooks': reactHooks },
    rules: reactHooks.configs.recommended.rules,
  },
  {
    // Config files, tests, the dev server's plugins (dev/) and build scripts (scripts/) run in Node.
    files: ['*.config.js', 'src/**/*.test.{js,jsx}', 'dev/**', 'scripts/**'],
    languageOptions: { globals: { ...globals.node } },
  },
];
