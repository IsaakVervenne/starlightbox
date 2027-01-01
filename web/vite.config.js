import react from '@vitejs/plugin-react';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import { fixtureApi } from './dev/fixtureApi.js';
import { APP_NAME, buildLinks } from './scripts/links.mjs';
import { licences, onlyListedPackages } from './scripts/licences.mjs';

const title = { name: 'app-title', transformIndexHtml: (html) => html.replace('__APP_NAME__', APP_NAME) };
const root = fileURLToPath(new URL('.', import.meta.url));

export default defineConfig(({ mode }) => ({
  // fixtureApi answers /api/current and /snapshots/… from fixtures/ in the dev server only (web/README.md).
  plugins: [react(), title, fixtureApi(), licences(root), onlyListedPackages(root), mode === 'demo' && staticDemo()],
  worker: { plugins: () => [onlyListedPackages(root)] },
  // The version and the two outside addresses the page links to (src/lib/links.js).
  define: { __APP_NAME__: JSON.stringify(APP_NAME), ...buildLinks(root) },
  test: {
    // Pure logic only; a test that needs a DOM can opt in with `// @vitest-environment jsdom`.
    environment: 'node',
    include: ['src/**/*.test.{js,jsx}', 'dev/**/*.test.js'],
  },
}));

/**
 * `vite build --mode demo`: the app without a server, on the files that demo/ makes. Two modules get another one
 * in their place, and no source file asks whether this is the demo, so every other build is what it was.
 */
function staticDemo() {
  const instead = { '/src/lib/api.js': '/src/lib/demoApi.js', '/src/components/Shell.jsx': '/src/components/DemoShell.jsx' };
  // The browser itself refuses every request to another site.
  const policy = "default-src 'self'; img-src 'self' blob: data:; worker-src 'self' blob:; style-src 'self' 'unsafe-inline'; base-uri 'none'";
  return {
    name: 'static-demo',
    enforce: 'pre',
    config: () => ({ base: './' }), // it may live in a subfolder
    async resolveId(source, importer) {
      const found = importer && (await this.resolve(source, importer, { skipSelf: true }));
      const [from, to] = Object.entries(instead).find(([file]) => found?.id.endsWith(file)) ?? [];
      return from && !importer.endsWith(to) ? found.id.replace(from, to) : null;
    },
    transform(code, id) {
      if (id.endsWith('/src/lib/links.js')) return code.replace("'/licences.txt'", "'./licences.txt'");
      return null;
    },
    transformIndexHtml: (html) => ({
      html,
      tags: [{ tag: 'meta', attrs: { 'http-equiv': 'Content-Security-Policy', content: policy }, injectTo: 'head-prepend' }],
    }),
  };
}
