import { expect, it } from 'vitest';
import { utils, write } from 'xlsx';
import { buildImportPayload } from './importPayload';

const HEADERS = ['采购金额(产品-RMB)', '店铺名称', '产品ID'];

function buffer(rows: unknown[][], headers: unknown[] = HEADERS): ArrayBuffer {
  const book = utils.book_new();
  utils.book_append_sheet(book, utils.aoa_to_sheet([headers, ...rows]), 'TEST');
  return write(book, { type: 'array', bookType: 'xlsx' }) as ArrayBuffer;
}

it('extracts rows with cell kinds and skips empty rows', () => {
  const payload = buildImportPayload(buffer([
    ['10', 'TEST 店铺', '1730000000000000001'],
    [null, null, null],
    ['20.5', 'TEST 店铺', '1730000000000000002'],
  ]));
  expect(payload.rows).toEqual([
    { row: 2, shopName: 'TEST 店铺', spuId: '1730000000000000001', spuIdKind: 's', amount: '10', amountKind: 's' },
    { row: 4, shopName: 'TEST 店铺', spuId: '1730000000000000002', spuIdKind: 's', amount: '20.5', amountKind: 's' },
  ]);
});

it('marks numeric cells so the server can reject precision-loss IDs', () => {
  const payload = buildImportPayload(buffer([[12.5, 'TEST', 1730000000000000001]]));
  const row = payload.rows[0];
  expect(row.amount).toBe('12.5'); expect(row.amountKind).toBe('n');
  expect(row.spuIdKind).toBe('n'); expect(row.spuId).not.toBe('1730000000000000001');
});

it('normalizes headers with whitespace and trailing punctuation', () => {
  const payload = buildImportPayload(buffer([['9', 'TEST', 'TEST_a']], [' 采购金额（产品-RMB） ', '店铺名称', '产品ID，']));
  expect(payload.rows[0].spuId).toBe('TEST_a');
});

it('works without the optional shop column', () => {
  const payload = buildImportPayload(buffer([['9', 'TEST_a']], ['采购金额(产品-RMB)', '产品ID']));
  expect(payload.rows[0]).toEqual({ row: 2, shopName: '', spuId: 'TEST_a', spuIdKind: 's', amount: '9', amountKind: 's' });
});

it('rejects missing or duplicated headers', () => {
  expect(() => buildImportPayload(buffer([['1', 'a']], ['TEST wrong', '产品ID']))).toThrow(/表头必须包含且仅包含一列：采购金额/);
  expect(() => buildImportPayload(buffer([['1', 'a']], ['采购金额(产品-RMB)', '采购金额(产品-RMB)']))).toThrow(/表头必须包含且仅包含一列/);
  expect(() => buildImportPayload(buffer([['1', 'a', 'b', 'c']], ['采购金额(产品-RMB)', '产品ID', '店铺名称', '店铺名称']))).toThrow('店铺名称列重复');
});

it('rejects empty sheets and unreadable files', () => {
  expect(() => buildImportPayload(buffer([]))).toThrow('工作表没有数据');
  expect(() => buildImportPayload(new TextEncoder().encode('TEST').buffer as ArrayBuffer)).toThrow('无法读取文件');
});
