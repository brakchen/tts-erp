import { expect, it } from 'vitest';

// Catch literal loading copy in JSX, including newly added pages and dialogs.
// Dynamic progress messages are covered by the component and toast lifecycle tests.
it('keeps loading notices out of page content', () => {
  const sources = import.meta.glob<string>(['/src/**/*.tsx', '!/src/**/*.test.tsx'], {
    query: '?raw', import: 'default', eager: true,
  });
  expect(sources['/src/pages/spu-profitability/index.tsx']).toBeDefined();
  const violations: string[] = [];
  const inline = />\s*(?:正在(?:重新)?(?:加载|计算|读取|查询|搜索|上传|连接|准备|保存|校验|刷新)|(?:加载|读取|查询|搜索|刷新)中)/u;
  for (const [file, source] of Object.entries(sources)) {
    const match = inline.exec(source);
    if (match) violations.push(file + ':' + source.slice(0, match.index).split('\n').length);
  }
  expect(violations).toEqual([]);
});
