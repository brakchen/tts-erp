import { globSync, readFileSync } from 'node:fs';
import { dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { configDefaults, defineConfig } from 'vitest/config';

// Only audited, DOM-free tests opt into Node. New tests retain jsdom by default;
// storage, bootstrap and component/hook tests still need the browser setup.
const nodeTestFiles = [
  'src/pages/ad-daily/contracts.test.ts',
  'src/pages/ad-daily/query.test.ts',
  'src/pages/runtime-configs/enum-map.test.ts',
  'src/pages/intercept-configs/contracts.test.ts',
  'src/pages/media-assets/contracts.test.ts',
  'src/pages/runtime-configs/json.test.ts',
  'src/pages/shops/contracts.test.ts',
  'src/shared/api/paths.test.ts',
  'src/shared/shop-name.test.ts',
];

// These files share the same two table doubles. A file needing another table
// implementation or conflicting module mocks belongs in the isolated project.
const sharedLiteTableFiles = [
  'src/pages/ad-daily/index.test.tsx',
  'src/pages/alibaba-refunds/index.test.tsx',
  'src/pages/bi-cockpit/OutstandingProfit.test.tsx',
  'src/pages/bi-cockpit/ShopComparison.test.tsx',
  'src/pages/daily-video/index.test.tsx',
  'src/pages/daily-video/Inventory.test.tsx',
  'src/pages/daily-video-devices/index.test.tsx',
  'src/pages/dashboard/index.test.tsx',
  'src/pages/intercept-configs/index.test.tsx',
  'src/pages/intercept-requests/index.test.tsx',
  'src/pages/intercept-stats/index.test.tsx',
  'src/pages/manual-costs/index.test.tsx',
  'src/pages/runninghub/index.test.tsx',
  'src/pages/runtime-configs/EnumMapEditor.test.tsx',
  'src/pages/runtime-configs/index.test.tsx',
  'src/pages/shops/index.test.tsx',
  'src/pages/sync-jobs/index.test.tsx',
  'src/pages/users/index.test.tsx',
];

const isolatedNativeFiles = [
  'src/pages/after-sales/index.test.tsx',
  'src/pages/bi-cockpit/ForecastSources.test.tsx',
  'src/pages/bi-cockpit/TableColumnWidths.test.tsx',
  'src/pages/daily-video-devices/table-widths.test.tsx',
  'src/pages/intercept-configs/table-widths.test.tsx',
  'src/pages/intercept-requests/columnWidths.test.tsx',
  'src/pages/intercept-stats/columnWidths.test.tsx',
  'src/pages/manual-costs/CostImport.test.tsx',
  'src/pages/manual-costs/column-widths.test.tsx',
  'src/pages/manual-costs/legacy-compat.test.tsx',
  'src/pages/media-assets/workflows.tags.test.tsx',
  'src/pages/message/index.test.tsx',
  'src/pages/runtime-configs/column-widths.test.tsx',
  'src/pages/runninghub/table-widths.test.tsx',
  'src/pages/sync-jobs/column-widths.test.tsx',
  'src/pages/users/column-widths.test.tsx',
  'src/pages/users/headers.test.tsx',
  'src/pages/users/lifetimes.test.tsx',
  'src/pages/users/recovery.test.tsx',
  'src/shared/notice-toast.test.tsx',
  'src/shared/read-toast.test.tsx',
  'src/shared/sync-freshness.test.tsx',
  'src/shared/table/VirtualizedTable.test.tsx',
];
const projectRoot = dirname(fileURLToPath(import.meta.url));
const sharedPlainFiles = globSync('src/**/*.test.{ts,tsx}', { cwd: projectRoot })
  .map(file => file.replaceAll('\\', '/'))
  .filter(file => !nodeTestFiles.includes(file) && !sharedLiteTableFiles.includes(file) && !isolatedNativeFiles.includes(file))
  .filter(file => !/\bvi\.(?:mock|doMock|unmock|resetModules)\s*\(/.test(readFileSync(`${projectRoot}/${file}`, 'utf8')));

export default defineConfig({
  base: './',
  plugins: [react(), tailwindcss()],
  cacheDir: '.cache/vite',
  server: {
    host: '127.0.0.1',
    strictPort: true,
    cors: { origin: /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/ },
  },
  build: {
    manifest: true,
    license: true,
    rolldownOptions: { input: 'src/main.tsx' },
  },
  test: {
    // One admitted heavy suite owns host capacity. Three workers fit the
    // fixed VM budget; uncoordinated/manual runs retain the two-worker limit.
    maxWorkers: process.env.TTS_ERP_TEST_CAPACITY_CLASS === 'heavy' ? 3 : 2,
    clearMocks: true,
    restoreMocks: true,
    // Native projects retain path/name filtering and the shared JSON reporter.
    // Compatible table doubles and mock-free files share a worker's DOM.
    // Conflicting mocks and timing- or Node-specific integrations stay isolated.
    // All projects share the same fixed worker budget.
    projects: [
      {
        extends: true,
        test: {
          name: 'node',
          environment: 'node',
          include: nodeTestFiles,
        },
      },
      {
        extends: true,
        test: {
          name: 'lite-table',
          pool: 'vmThreads',
          environment: './src/test/reused-jsdom.ts',
          isolate: false,
          include: sharedLiteTableFiles,
          setupFiles: ['./src/test/setup.ts', './src/test/shared-lifecycle.ts'],
        },
      },
      {
        extends: true,
        test: {
          name: 'plain-dom',
          pool: 'vmThreads',
          environment: './src/test/reused-jsdom.ts',
          isolate: false,
          include: sharedPlainFiles,
          setupFiles: ['./src/test/setup.ts', './src/test/shared-lifecycle.ts'],
        },
      },
      {
        extends: true,
        test: {
          name: 'jsdom',
          environment: 'jsdom',
          include: ['src/**/*.test.{ts,tsx}'],
          exclude: [...configDefaults.exclude, ...nodeTestFiles, ...sharedLiteTableFiles, ...sharedPlainFiles],
          setupFiles: ['./src/test/setup.ts'],
        },
      },
    ],
  },
});
