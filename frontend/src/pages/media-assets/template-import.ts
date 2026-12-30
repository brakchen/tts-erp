export interface TemplateGroup {
  category: string;
  template: string;
  packName: string;
  files: File[];
}

import { maximumVideoBytes } from './media-upload';

export interface TemplateCollection {
  groups: TemplateGroup[];
  ignored: number;
  oversize: string[];
}

const supportedTypes = new Set(['video/mp4', 'video/webm', 'video/quicktime']);
const templatePattern = /^模板[0-9]+$/u;
const shotPattern = /分镜(\d+)/u;
const natural = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' });

function compareFiles(left: File, right: File) {
  const leftShot = shotPattern.exec(left.name);
  const rightShot = shotPattern.exec(right.name);
  if (leftShot && rightShot) {
    const difference = Number(leftShot[1]) - Number(rightShot[1]);
    if (difference) return difference;
  } else if (leftShot || rightShot) {
    return leftShot ? -1 : 1;
  }
  return natural.compare(left.name, right.name);
}

export function collectTemplateGroups(files: File[]): TemplateCollection {
  const groups = new Map<string, TemplateGroup>();
  const oversize: string[] = [];
  let ignored = 0;
  for (const file of files) {
    const parts = (file.webkitRelativePath || '').replace(/\\/g, '/').split('/');
    const category = (parts.at(-3) ?? '').trim();
    const template = (parts.at(-2) ?? '').trim();
    if (file.size > maximumVideoBytes) {
      oversize.push(file.name);
      ignored++;
      continue;
    }
    const valid = file.size > 0 && supportedTypes.has(file.type) && parts.length >= 3
      && parts.every((part) => part && part !== '.' && part !== '..')
      && templatePattern.test(template) && parts.at(-1) === file.name;
    if (!valid) {
      ignored++;
      continue;
    }
    const key = `${category}/${template}`;
    const group = groups.get(key) ?? {
      category,
      template,
      packName: `${category} / ${template}`,
      files: [],
    };
    group.files.push(file);
    groups.set(key, group);
  }
  const ordered = [...groups.values()];
  for (const group of ordered) group.files.sort(compareFiles);
  ordered.sort((left, right) => natural.compare(left.packName, right.packName));
  return { groups: ordered, ignored, oversize };
}
