function assertLocalPath(path: string): void {
  const decoded = decodeURIComponent(path.split(/[?#]/, 1)[0]);
  if (!decoded.startsWith('/') || decoded.startsWith('//') || /\\/.test(decoded) || hasControlCharacter(decoded)
    || decoded.split('/').some((part) => part === '.' || part === '..')) {
    throw new Error('Expected a same-origin absolute path without traversal');
  }
}

/** Control characters are invisible in a URL and never valid in a same-origin path. */
function hasControlCharacter(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code <= 0x1f || code === 0x7f) return true;
  }
  return false;
}

/** Add the server-owned deployment prefix once; never accept external URLs. */
export function pathFor(rootPath: string, path: string): string {
  const root = rootPath.replace(/\/+$/, '');
  if (root) {
    assertLocalPath(root);
    if (/[?#]/.test(root)) throw new Error('Deployment prefix cannot contain a query or fragment');
  }
  assertLocalPath(path);
  const pathname = path.split(/[?#]/, 1)[0];
  return root && pathname !== root && !pathname.startsWith(`${root}/`) ? `${root}${path}` : path;
}
