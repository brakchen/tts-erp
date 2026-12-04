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
    // One admitted heavy suite owns host capacity. Three forks fit the
    // fixed VM budget; uncoordinated/manual runs retain the two-worker limit.
    maxWorkers: process.env.TTS_ERP_TEST_CAPACITY_CLASS === 'heavy' ? 3 : 2,
    clearMocks: true,
    restoreMocks: true,
    // Native projects retain path/name filtering and the shared JSON reporter.
    // Both inherit the same worker budget and default per-file isolation.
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
          name: 'jsdom',
          environment: 'jsdom',
          include: ['src/**/*.test.{ts,tsx}'],
          exclude: [...configDefaults.exclude, ...nodeTestFiles],
          setupFiles: ['./src/test/setup.ts'],
        },
      },
    ],
  },
});
