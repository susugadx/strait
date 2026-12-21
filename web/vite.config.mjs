import { readFileSync } from 'node:fs';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vite';

const includeLicenses = {
  name: 'strait-license-notices',
  apply: 'build',
  transformIndexHtml: {
    order: 'post',
    handler(html) {
      // ビルド時の依存ではなく、ブラウザーに配信する実装のライセンスを同梱する。
      const files = [
        '../LICENSE',
        './node_modules/react/LICENSE',
        './node_modules/react-dom/LICENSE',
        './node_modules/scheduler/LICENSE',
        './node_modules/@tanstack/query-core/LICENSE',
        './node_modules/@tanstack/react-query/LICENSE',
        './node_modules/tailwindcss/LICENSE',
      ];
      const notices = new Set(files.map((path) => readFileSync(new URL(path, import.meta.url), 'utf8').replaceAll('\r\n', '\n').trim()));
      return `${html.trimEnd()}\n<!--\n${[...notices].join('\n\n')}\n-->\n`;
    },
  },
};

export default defineConfig({
  plugins: [tailwindcss(), includeLicenses],
  build: {
    cssCodeSplit: false,
    assetsInlineLimit: 0,
    modulePreload: false,
    rolldownOptions: {
      output: {
        entryFileNames: 'assets/app.js',
        assetFileNames: 'assets/app[extname]',
      },
    },
  },
});
