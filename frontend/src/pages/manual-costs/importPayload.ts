// Browser-side XLSX extraction for the purchase-cost import. SheetJS Community
// Edition 0.20.3 (Apache-2.0), https://cdn.sheetjs.com/xlsx-0.20.3/xlsx-0.20.3.tgz
// (npm's 0.18.5 is unmaintained with known advisories; the CDN tarball is the
// official channel) — parsing the workbook on the client keeps XML/ZIP memory
// pressure off the small server; the backend still performs every validation,
// match and average.
import { read } from 'xlsx';
import type { CellObject, WorkSheet } from 'xlsx';

export type CellKind = 's' | 'n' | 'f' | 'e' | 'b';
export interface ImportRow {
  row: number; shopName: string; spuId: string; spuIdKind: CellKind;
  amount: string | null; amountKind: CellKind;
}
export interface ImportPayload { rows: ImportRow[] }

const AMOUNT_HEADER = '采购金额(产品-RMB)';
const PRODUCT_HEADER = '产品ID';
const SHOP_HEADER = '店铺名称';
const MAX_ROWS = 50_000;

function normalize(value: unknown): string {
  return (value === null || value === undefined ? '' : String(value)).normalize('NFKC').trim();
}

// Mirror the openpyxl cell kinds the server understands; formula cells are
// rejected there, so flag them by the presence of a formula, not the cached type.
function kindOf(cell: CellObject | undefined): CellKind {
  if (!cell) return 's';
  if (cell.f !== undefined && cell.f !== null) return 'f';
  if (cell.t === 'n' || cell.t === 'd') return 'n';
  if (cell.t === 'b') return 'b';
  if (cell.t === 'e') return 'e';
  return 's';
}

export function buildImportPayload(buffer: ArrayBuffer): ImportPayload {
  let sheet: WorkSheet | undefined;
  try {
    // SheetJS happily falls back to plain-text parsing; only ZIP containers are .xlsx.
    const magic = new Uint8Array(buffer.slice(0, 2));
    if (magic[0] !== 0x50 || magic[1] !== 0x4b) throw new Error('not a zip');
    const workbook = read(buffer, { type: 'array', dense: true });
    sheet = workbook.Sheets[workbook.SheetNames[0]];
  } catch {
    throw new Error('无法读取文件，请上传有效的 .xlsx 工作簿');
  }
  const data = (sheet?.['!data'] ?? []) as (CellObject | undefined)[][];
  if (!data.length) throw new Error('工作表没有数据');
  const headers = data[0].map((cell) => normalize(cell?.v).replace(/[,，]+$/, ''));
  for (const required of [AMOUNT_HEADER, PRODUCT_HEADER]) {
    if (headers.filter((header) => header === required).length !== 1) throw new Error(`表头必须包含且仅包含一列：${required}`);
  }
  if (headers.filter((header) => header === SHOP_HEADER).length > 1) throw new Error('店铺名称列重复');
  const amountCol = headers.indexOf(AMOUNT_HEADER);
  const productCol = headers.indexOf(PRODUCT_HEADER);
  const shopCol = headers.indexOf(SHOP_HEADER);
  const rows: ImportRow[] = [];
  for (let index = 1; index < data.length; index += 1) {
    const cells = data[index] ?? [];
    const amountCell = cells[amountCol]; const productCell = cells[productCol];
    const shopCell = shopCol >= 0 ? cells[shopCol] : undefined;
    if ([amountCell, productCell, shopCell].every((cell) => !cell || cell.v === null || cell.v === undefined)) continue;
    if (rows.length >= MAX_ROWS) throw new Error('最多支持 50,000 行，请拆分文件');
    rows.push({
      row: index + 1,
      shopName: shopCol >= 0 ? normalize(shopCell?.v) : '',
      spuId: productCell ? normalize(productCell.v) : '',
      spuIdKind: kindOf(productCell),
      amount: !amountCell || amountCell.v === null || amountCell.v === undefined ? null : normalize(amountCell.v),
      amountKind: kindOf(amountCell),
    });
  }
  if (!rows.length) throw new Error('工作表没有数据');
  return { rows };
}
