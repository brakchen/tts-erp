import { Workbook } from 'exceljs';
import { describe, expect, it } from 'vitest';
import { buildSpuIdBuffer, spuIdFileName, uniqueSpuIds } from './exportIds';

// 导出内容必须逐格等于页面上呈现的 spu_id：不做格式化、换算或补零。
async function readSheet(ids: string[]): Promise<string[][]> {
  const bytes = await buildSpuIdBuffer(ids);
  const workbook = new Workbook();
  await workbook.xlsx.load(bytes as unknown as ArrayBuffer);
  const sheet = workbook.getWorksheet('SPU ID');
  if (!sheet) throw new Error('缺少 SPU ID 工作表');
  const rows: string[][] = [];
  sheet.eachRow((row) => { rows.push([String(row.getCell(1).value)]); });
  return rows;
}

describe('导出产品 ID 表格', () => {
  it('写入单列 SPU ID，表头固定且保留勾选顺序', async () => {
    expect(await readSheet(['TEST_B', 'TEST_A'])).toEqual([['SPU ID'], ['TEST_B'], ['TEST_A']]);
  });

  it('去掉空白项与重复勾选，不改变可见顺序', async () => {
    expect(await readSheet([' TEST_A ', 'TEST_B', 'TEST_A', '  '])).toEqual([['SPU ID'], ['TEST_A'], ['TEST_B']]);
  });

  it('长数字 ID 按文本列写入', async () => {
    const bytes = await buildSpuIdBuffer(['90071992547409931']);
    const workbook = new Workbook(); await workbook.xlsx.load(bytes as unknown as ArrayBuffer);
    const sheet = workbook.getWorksheet('SPU ID')!;
    expect(sheet.getCell('A2').numFmt).toBe('@');
    expect(String(sheet.getCell('A2').value)).toBe('90071992547409931');
  });

  it('没有勾选任何商品时不生成文件', async () => {
    await expect(buildSpuIdBuffer([])).rejects.toThrow('请先勾选要导出的产品 ID');
  });

  it('去重只合并同名 ID，不排序也不改大小写', () => {
    expect(uniqueSpuIds(['b', 'A', 'b', 'A'])).toEqual(['b', 'A']);
  });

  it('文件名去掉路径分隔符与空白，便于各系统保存', () => {
    expect(spuIdFileName('TEST/店 铺', '2026-12-03', 2)).toBe('spu-ids-TEST-店-铺-2026-12-03-2.xlsx');
    expect(spuIdFileName('   ', '2026-12-03', 0)).toBe('spu-ids-shop-2026-12-03-0.xlsx');
  });
});
