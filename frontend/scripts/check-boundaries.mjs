// Vite 8.3.5 (MIT), https://github.com/vitejs/vite. Parse TS/JSX without loading application code.
import assert from 'node:assert/strict';
import { globSync, readFileSync } from 'node:fs';
import { posix, sep } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { parseSync, Visitor } from 'vite';

const shell = 'app/AppShell.tsx';
const financialFields = new Set([
  'net_profit', 'current_net_profit', 'projected_net_profit', 'net_revenue',
  'spend', 'ad_spend', 'roi_real', 'ad_system_actual_roi', 'cogs_total',
]);

function property(node) {
  if (node?.type !== 'MemberExpression') return;
  return node.computed ? node.property.value : node.property.name;
}

function browserApi(node) {
  if (node.type === 'Identifier') return node.name;
  if (['window', 'globalThis', 'self'].includes(node.object?.name)) return property(node);
}

// Only recognize numeric row totals. Layout, selection and chart bounds also use reduce.
function addsFinancialField(call) {
  if (property(call.callee) !== 'reduce' || call.arguments[1]?.value !== 0) return false;
  const [{ body, params }] = call.arguments;
  if (body?.type !== 'BinaryExpression' || body.operator !== '+' || !params[1]?.name) return false;
  const isSum = node => node.type === 'Identifier' && node.name === params[0].name;
  let term = isSum(body.left) ? body.right : isSum(body.right) ? body.left : null;
  while (term) {
    if (term.type === 'LogicalExpression' && ['??', '||'].includes(term.operator)) term = term.left;
    else if (['Number', 'parseFloat'].includes(term.callee?.name)) term = term.arguments[0];
    else break;
  }
  return term?.object?.name === params[1].name && financialFields.has(property(term));
}

function check(file, text) {
  const { program, errors, module } = parseSync(file, text);
  assert.equal(errors.length, 0, file + ': ' + errors.map(error => error.message).join('\n'));
  const violations = [];
  function report(node, message) {
    const line = text.slice(0, node.start).split('\n').length;
    violations.push(file + ':' + line + ' ' + message);
  }
  const page = file.startsWith('pages/');
  function dependency({ source }) {
    if (typeof source?.value !== 'string') return;
    const target = posix.resolve('/src', posix.dirname(file), source.value);
    if ((file.startsWith('shared/') || file === shell) && target.startsWith('/src/pages/')) {
      report(source, '共享组件与骨架不能依赖页面');
    }
    if (file.startsWith('shared/api/') && ['react', 'react-dom', '@heroui/react'].includes(source.value)) {
      report(source, 'API 客户端不能依赖 UI');
    }
  }
  const hero = new Map(module.staticImports
    .filter(item => item.moduleRequest.value === '@heroui/react')
    .flatMap(item => item.entries.map(entry => [entry.localName.value, entry.importName.name])));
  let providers = 0;
  new Visitor({
    ImportDeclaration: dependency,
    ImportExpression: dependency,
    ExportNamedDeclaration: dependency,
    ExportAllDeclaration: dependency,
    CallExpression(node) {
      if (page && browserApi(node.callee) === 'fetch') report(node, '页面请求请使用 shared/api');
      if (addsFinancialField(node)) report(node, '财务合计由服务端返回');
    },
    NewExpression(node) {
      if (page && browserApi(node.callee) === 'XMLHttpRequest') report(node, '文件传输请使用 shared/api');
    },
    JSXOpeningElement({ name }) {
      const component = hero.get(name.object?.name);
      if (component === 'Toast' && name.property.name === 'Provider') {
        providers++;
        if (file !== shell || providers > 1) report(name, 'Toast.Provider 只在 AppShell 挂载一次');
      }
      if (component === 'Table' && name.property.name === 'Content'
        && page && !file.startsWith('pages/spu-profitability/')) report(name, '请复用 VirtualizedTable');
    },
  }).visit(program);
  if (file === shell && !providers) violations.push(file + ' 缺少 Toast.Provider');
  return violations;
}

test('shared UI, API transport and financial data boundaries', () => {
  const cwd = fileURLToPath(new URL('../src/', import.meta.url));
  const files = globSync('**/*.{ts,tsx}', { cwd }).map(name => name.split(sep).join('/'))
    .filter(name => !name.startsWith('test/') && !name.includes('.test.') && !name.endsWith('.d.ts'));
  assert.ok(files.includes(shell) && files.some(file => file.startsWith('pages/')));
  assert.deepEqual(files.flatMap(file => check(file, readFileSync(cwd + file, 'utf8'))), []);
});

test('detect direct violations without matching comments, test strings or presentation logic', () => {
  const page = 'pages/TEST_page.tsx';
  const imports = "import { Toast as T, Table as Grid } from '@heroui/react'; ";
  for (const bad of [
    'fetch(url)', 'window.fetch(url)', 'new XMLHttpRequest()', '<T.Provider/>', '<Grid.Content/>',
    'rows.reduce((s, row) => s + Number(row.net_profit ?? 0), 0)',
    'rows.reduce((s, row) => row["ad_spend"] + s, 0)',
  ]) assert.equal(check(page, imports + bad).length, 1, bad);
  assert.equal(check('shared/TEST_ui.ts', "export * from '../pages/a'").length, 1);
  assert.equal(check('shared/TEST_ui.ts', "import A from '../pages/a'").length, 1);
  assert.equal(check('shared/api/TEST_client.ts', "import('react')").length, 1);
  assert.equal(check(shell, imports).length, 1);
  assert.equal(check(shell, imports + '<><T.Provider/><T.Provider/></>').length, 1);
  assert.deepEqual(check(page, imports + [
    "// fetch(url)", "const copy = '<T.Provider/>';", "cache.fetch(key);", "<Grid.Column/>;",
    'rows.reduce((s, row) => s + row.width, 0);', 'rows.reduce((s, row) => Math.min(s, row.net_profit), 0);',
  ].join('\n')), []);
});
