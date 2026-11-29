// Only local administrator configuration supplies executable paths, never API input.
// Node cannot directly spawn Windows npm .cmd/.ps1 shims with shell:false:
// https://nodejs.org/api/child_process.html#spawning-bat-and-cmd-files-on-windows
import { isAbsolute, extname } from 'node:path';
import { statSync } from 'node:fs';

export function cliCommand(config) {
  const script = config.ziniaoNodeScript;
  const executable = config.ziniaoExecutable;
  if (Boolean(script) === Boolean(executable)) throw new Error('ZINIAO_COMMAND_CONFIGURATION_INVALID');
  const target = script || executable;
  if (typeof target !== 'string' || !isAbsolute(target) || !statSync(target).isFile()) {
    throw new Error('ZINIAO_COMMAND_PATH_INVALID');
  }
  const extension = extname(target).toLowerCase();
  if (script) {
    if (!['.js', '.cjs', '.mjs'].includes(extension)) throw new Error('ZINIAO_SCRIPT_TYPE_INVALID');
    return { executable: process.execPath, prefix: [target] };
  }
  if (['.cmd', '.bat', '.ps1'].includes(extension) || (process.platform === 'win32' && extension !== '.exe')) {
    throw new Error('ZINIAO_NATIVE_EXECUTABLE_REQUIRED');
  }
  return { executable: target, prefix: [] };
}
