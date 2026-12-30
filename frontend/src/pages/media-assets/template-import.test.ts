import { describe, expect, it } from 'vitest';
import { collectTemplateGroups } from './template-import';

function video(path: string, name = path.split('/').at(-1) ?? 'clip.mp4', type = 'video/mp4') {
  const file = new File(['TEST_video'], name, { type });
  Object.defineProperty(file, 'webkitRelativePath', { value: path });
  return file;
}

describe('template folder collection', () => {
  it('groups only direct clips in numbered template folders and sorts shots naturally', () => {
    const result = collectTemplateGroups([
      video('视频素材/短袖模板/模板2/提花_分镜10_收尾.mp4'),
      video('视频素材/短袖模板/模板2/提花_分镜2_中段.mp4'),
      video('视频素材/短袖模板/模板2/提花_分镜1_开场.mp4'),
      video('视频素材/短袖模板/模板2/百搭模板.mp4'),
      video('视频素材/短袖模板/模板10/另一模板.mp4'),
      video('视频素材/短袖模板/原视频.mp4'),
      video('视频素材/短袖模板/模板2/备份/嵌套.mp4'),
      video('视频素材/衬衫模板 简单无大动作/衬衫模板.mp4'),
      video('视频素材/短袖模板/模板2/其他.mkv', '其他.mkv', 'video/x-matroska'),
    ]);

    expect(result.ignored).toBe(4);
    expect(result.groups.map((group) => group.packName)).toEqual(['短袖模板 / 模板2', '短袖模板 / 模板10']);
    expect(result.groups[0].files.map((file) => file.name)).toEqual([
      '提花_分镜1_开场.mp4', '提花_分镜2_中段.mp4', '提花_分镜10_收尾.mp4', '百搭模板.mp4',
    ]);
    expect(result.groups[0].category).toBe('短袖模板');
    expect(result.groups[0].template).toBe('模板2');
  });

  it('keeps parallel shot variants in natural filename order and accepts WebM and MOV', () => {
    const result = collectTemplateGroups([
      video('长袖视频模板/模板1/乙_分镜1.mp4'),
      video('长袖视频模板/模板1/甲_分镜1.mp4'),
      video('长袖视频模板/模板1/片段.webm', '片段.webm', 'video/webm'),
      video('长袖视频模板/模板1/片段.mov', '片段.mov', 'video/quicktime'),
    ]);

    expect(result.ignored).toBe(0);
    expect(result.groups).toHaveLength(1);
    expect(result.groups[0].files.map((file) => file.name)).toEqual([
      '甲_分镜1.mp4', '乙_分镜1.mp4', '片段.mov', '片段.webm',
    ]);
  });

  it('rejects videos over the 200 MiB upload limit before import', () => {
    const oversized = video('分类/模板1/超限.mp4');
    Object.defineProperty(oversized, 'size', { value: 200 * 1024 * 1024 + 1 });
    const result = collectTemplateGroups([oversized, video('分类/模板1/正常.mp4')]);

    expect(result.groups.map((group) => group.files.map((file) => file.name))).toEqual([['正常.mp4']]);
    expect(result.oversize).toEqual(['超限.mp4']);
    expect(result.ignored).toBe(1);
  });

  it('ignores empty, unsafe and non-directory selections', () => {
    const empty = new File([], '空.mp4', { type: 'video/mp4' });
    Object.defineProperty(empty, 'webkitRelativePath', { value: '分类/模板1/空.mp4' });
    const plain = new File(['TEST_video'], '普通.mp4', { type: 'video/mp4' });
    const result = collectTemplateGroups([
      empty,
      plain,
      video('../分类/模板1/逃逸.mp4'),
      video('分类/模板1/../逃逸.mp4'),
    ]);

    expect(result.groups).toEqual([]);
    expect(result.ignored).toBe(4);
  });
});
