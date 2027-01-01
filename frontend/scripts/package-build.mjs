// Package Vite's maintained manifest/asset format; retain old content-addressed releases.
import { createHash, randomUUID } from 'node:crypto';
import { copyFile, mkdir, readFile, readdir, rename, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const frontend = fileURLToPath(new URL('../', import.meta.url));
const source = path.resolve(process.argv[2] ?? path.join(frontend, 'dist'));
const target = path.resolve(process.argv[3] ?? path.join(frontend, '../tts_erp_v2/static/frontend'));
const ENTRY_KEY = 'src/main.tsx';
// The frontend owns the pageId -> module mapping; packaging only reads it.
const PAGE_LOADER = path.join(frontend, 'src/app/page-loader.ts');

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function manifestList(record, key) {
  const value = Object.hasOwn(record, key) ? record[key] : [];
  if (!Array.isArray(value) || value.some((item) => typeof item !== 'string')) throw new Error('Invalid manifest list');
  return value;
}

async function filesIn(directory, prefix = '') {
  const files = [];
  for (const item of await readdir(directory, { withFileTypes: true })) {
    const name = path.posix.join(prefix, item.name);
    if (item.isSymbolicLink()) throw new Error('Build artifacts cannot contain symlinks');
    if (item.isDirectory()) files.push(...await filesIn(path.join(directory, item.name), name));
    else if (item.isFile()) files.push(name);
    else throw new Error('Build artifacts must be regular files');
  }
  return files.sort();
}

function validateManifest(manifest, files) {
  if (!isRecord(manifest) || !isRecord(manifest[ENTRY_KEY]) || manifest[ENTRY_KEY].isEntry !== true) {
    throw new Error('Missing Vite main entry');
  }
  const available = new Set(files);
  function asset(name, suffixes) {
    if (typeof name !== 'string' || !name || /[\\%?#:]|[^\u0021-\uFFFF]/.test(name)
        || name.split('/').some((part) => ['', '.', '..'].includes(part)) || !available.has(name)) {
      throw new Error('Missing or escaping frontend asset');
    }
    if (suffixes && !suffixes.some((suffix) => name.endsWith(suffix))) throw new Error('Invalid frontend asset type');
  }
  // Mirror the serving edge: validate eager AND lazy closure before selecting it.
  // Inventory membership confines all paths to regular, non-symlink input files.
  const visited = new Set();
  const pending = [ENTRY_KEY];
  while (pending.length) {
    const key = pending.pop();
    if (visited.has(key)) continue;
    const record = manifest[key];
    if (!isRecord(record)) throw new Error('Missing manifest chunk');
    asset(record.file, ['.js', '.mjs']);
    for (const name of manifestList(record, 'css')) asset(name, ['.css']);
    for (const name of manifestList(record, 'assets')) asset(name);
    visited.add(key);
    pending.push(...manifestList(record, 'imports'), ...manifestList(record, 'dynamicImports'));
  }
}

function readPageModules(loaderSource) {
  const pattern = /(['"]?)([A-Za-z0-9_-]+)\1\s*:\s*\(\)\s*=>\s*import\(\s*(['"])([^'"]+)\3\s*\)/g;
  const modules = new Map();
  for (const match of loaderSource.matchAll(pattern)) modules.set(match[2], match[4]);
  if (modules.size === 0) throw new Error('No page modules found in page-loader.ts');
  return modules;
}

// Page chunk plus its transitive static imports, so the server can preload the
// whole closure instead of discovering it after the entry bundle has executed.
function pageChunks(manifest, modules) {
  const pages = {};
  const unresolved = [];
  for (const [pageId, specifier] of modules) {
    const base = path.posix.normalize(path.posix.join('src/app', specifier));
    const key = [`${base}/index.tsx`, `${base}.tsx`, `${base}/index.ts`, `${base}.ts`]
      .find((candidate) => Object.hasOwn(manifest, candidate));
    // A synthetic manifest without page chunks stays packageable; a real build
    // always emits them because page-loader is reachable from the entry.
    if (!key) { unresolved.push(pageId); continue; }
    const files = [];
    const visited = new Set();
    const pending = [key];
    while (pending.length) {
      const current = pending.pop();
      if (visited.has(current) || current === ENTRY_KEY) continue;
      const record = manifest[current];
      if (!isRecord(record)) throw new Error('Missing manifest chunk');
      visited.add(current);
      if (typeof record.file !== 'string') throw new Error('Invalid script asset');
      if (!files.includes(record.file)) files.push(record.file);
      pending.push(...manifestList(record, 'imports'));
    }
    pages[pageId] = files;
  }
  return { pages, unresolved };
}

try {
  if (target === source || target.startsWith(source + path.sep)) throw new Error('Output cannot be inside input');
  const files = await filesIn(source);
  const manifest = JSON.parse(await readFile(path.join(source, '.vite/manifest.json'), 'utf8'));
  validateManifest(manifest, files);
  const { pages, unresolved } = pageChunks(manifest, readPageModules(await readFile(PAGE_LOADER, 'utf8')));
  const hash = createHash('sha256');
  for (const name of files) {
    const bytes = await readFile(path.join(source, name));
    hash.update(name + '\0' + bytes.length + '\0');
    hash.update(bytes);
  }
  const releaseId = 'build-' + hash.digest('hex').slice(0, 20);
  const release = path.join(target, releaseId);
  for (const name of files) {
    const output = path.join(release, name);
    await mkdir(path.dirname(output), { recursive: true });
    await copyFile(path.join(source, name), output);
  }
  await writeFile(path.join(release, 'pages.json'), JSON.stringify({ pages }) + '\n');
  // Select only a fully copied package. Never remove the previous release assets.
  const temporary = path.join(target, '.release-' + randomUUID() + '.tmp');
  await writeFile(temporary, JSON.stringify({ releaseId }) + '\n', { flag: 'wx' });
  await rename(temporary, path.join(target, 'release.json'));
  console.log(JSON.stringify({ releaseId, unresolvedPages: unresolved }));
} catch (error) {
  console.error(error instanceof Error ? error.message : 'Frontend packaging failed');
  process.exitCode = 1;
}
