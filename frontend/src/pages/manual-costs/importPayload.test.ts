import ExcelJS from 'exceljs';
import { expect, it } from 'vitest';
import { buildImportPayload } from './importPayload';

const HEADERS = ['采购金额(产品-RMB)', '店铺名称', '产品ID'];

async function buffer(rows: unknown[][], headers: unknown[] = HEADERS): Promise<ArrayBuffer> {
  const workbook = new ExcelJS.Workbook();
  const sheet = workbook.addWorksheet('TEST');
  sheet.addRow(headers);
  rows.forEach((row) => { sheet.addRow(row); });
  const out = await workbook.xlsx.writeBuffer();
  return out as unknown as ArrayBuffer;
}

it('extracts rows with cell kinds and skips empty rows', async () => {
  const payload = await buildImportPayload(await buffer([
    ['10', 'TEST 店铺', '1730000000000000001'],
    [null, null, null],
    ['20.5', 'TEST 店铺', '1730000000000000002'],
  ]));
  expect(payload.rows).toEqual([
    { row: 2, shopName: 'TEST 店铺', spuId: '1730000000000000001', spuIdKind: 's', amount: '10', amountKind: 's' },
    { row: 4, shopName: 'TEST 店铺', spuId: '1730000000000000002', spuIdKind: 's', amount: '20.5', amountKind: 's' },
  ]);
});

it('marks numeric cells so the server can reject precision-loss IDs', async () => {
  const payload = await buildImportPayload(await buffer([[12.5, 'TEST', Number('1730000000000000001')]]));
  const row = payload.rows[0];
  expect(row.amount).toBe('12.5'); expect(row.amountKind).toBe('n');
  expect(row.spuIdKind).toBe('n'); expect(row.spuId).not.toBe('1730000000000000001');
});

it('flags formula cells for server-side rejection', async () => {
  const workbook = new ExcelJS.Workbook();
  const sheet = workbook.addWorksheet('TEST');
  sheet.addRow(HEADERS);
  sheet.addRow([{ formula: '1+2', result: 3 }, 'TEST', 'TEST_a']);
  const out = await workbook.xlsx.writeBuffer();
  const payload = await buildImportPayload(out as unknown as ArrayBuffer);
  expect(payload.rows[0].amountKind).toBe('f');
});

it('treats merged slave shop cells as empty like the server parser', async () => {
  const workbook = new ExcelJS.Workbook();
  const sheet = workbook.addWorksheet('TEST');
  sheet.addRow(HEADERS);
  sheet.addRow(['10', 'TEST 店铺', 'TEST_a']);
  sheet.addRow(['20', null, 'TEST_b']);
  sheet.mergeCells('B2:B3');
  const out = await workbook.xlsx.writeBuffer();
  const payload = await buildImportPayload(out as unknown as ArrayBuffer);
  expect(payload.rows[0].shopName).toBe('TEST 店铺');
  expect(payload.rows[1].shopName).toBe('');
});

it('normalizes headers with whitespace and trailing punctuation', async () => {
  const payload = await buildImportPayload(await buffer([['9', 'TEST', 'TEST_a']], [' 采购金额（产品-RMB） ', '店铺名称', '产品ID，']));
  expect(payload.rows[0].spuId).toBe('TEST_a');
});

it('works without the optional shop column', async () => {
  const payload = await buildImportPayload(await buffer([['9', 'TEST_a']], ['采购金额(产品-RMB)', '产品ID']));
  expect(payload.rows[0]).toEqual({ row: 2, shopName: '', spuId: 'TEST_a', spuIdKind: 's', amount: '9', amountKind: 's' });
});

it('rejects missing or duplicated headers', async () => {
  await expect(buildImportPayload(await buffer([['1', 'a']], ['TEST wrong', '产品ID']))).rejects.toThrow(/表头必须包含且仅包含一列：采购金额/);
  await expect(buildImportPayload(await buffer([['1', 'a']], ['采购金额(产品-RMB)', '采购金额(产品-RMB)']))).rejects.toThrow(/表头必须包含且仅包含一列/);
  await expect(buildImportPayload(await buffer([['1', 'a', 'b', 'c']], ['采购金额(产品-RMB)', '产品ID', '店铺名称', '店铺名称']))).rejects.toThrow('店铺名称列重复');
});

it('rejects empty sheets and unreadable files', async () => {
  await expect(buildImportPayload(await buffer([]))).rejects.toThrow('工作表没有数据');
  await expect(buildImportPayload(new TextEncoder().encode('TEST').buffer as ArrayBuffer)).rejects.toThrow('无法读取文件');
});
