// Browser-side XLSX extraction for the purchase-cost import. ExcelJS 4.4.0 (MIT),
// https://github.com/exceljs/exceljs — actively maintained and on the npm registry,
// so restricted networks can install it (SheetJS's fixed releases are only on
// cdn.sheetjs.com, which deployment hosts cannot reach; npm's xlsx@0.18.5 is
// unmaintained with known advisories). ExcelJS's transitive uuid advisory
// (GHSA-w5hq-g745-h8pq) only affects callers passing output buffers, which neither
// ExcelJS's parse path nor this module does. Parsing on the client keeps XML/ZIP
// memory pressure off the small server; the backend still performs every
// validation, match and average.
import ExcelJS from 'exceljs';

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

function textOf(cell: ExcelJS.Cell): string {
  const value = cell.value as unknown;
  if (value === null || value === undefined) return '';
  if (value instanceof Date) return String(value);
  if (typeof value === 'object') {
    if ('richText' in value) return (value as ExcelJS.CellRichTextValue).richText.map((part) => part.text).join('');
    if ('result' in value) {
      const result = (value as ExcelJS.CellFormulaValue).result as unknown;
      return result === null || result === undefined ? String((value as ExcelJS.CellFormulaValue).formula) : String(result);
    }
    if ('text' in value) return String((value as ExcelJS.CellHyperlinkValue).text);
    if ('error' in value) return String((value as ExcelJS.CellErrorValue).error);
  }
  return String(value);
}

function normalize(value: unknown): string {
  return (value === null || value === undefined ? '' : String(value)).normalize('NFKC').trim();
}

// Mirror the openpyxl cell kinds the server understands; dates arrive as
// numeric-ish values and are rejected there just like openpyxl rejects them.
function kindOf(cell: ExcelJS.Cell | undefined): CellKind {
  if (!cell) return 's';
  if (cell.type === ExcelJS.ValueType.Formula) return 'f';
  if (cell.type === ExcelJS.ValueType.Boolean) return 'b';
  if (cell.type === ExcelJS.ValueType.Error) return 'e';
  if (cell.type === ExcelJS.ValueType.Number || cell.type === ExcelJS.ValueType.Date) return 'n';
  return 's';
}

function isBlank(cell: ExcelJS.Cell | undefined): boolean {
  return !cell || cell.type === ExcelJS.ValueType.Null || cell.type === ExcelJS.ValueType.Merge || textOf(cell) === '';
}

export async function buildImportPayload(buffer: ArrayBuffer): Promise<ImportPayload> {
  const workbook = new ExcelJS.Workbook();
  try {
    await workbook.xlsx.load(buffer);
  } catch {
    throw new Error('无法读取文件，请上传有效的 .xlsx 工作簿');
  }
  const sheet = workbook.worksheets[0];
  if (!sheet || sheet.actualRowCount === 0) throw new Error('工作表没有数据');
  const headerRow = sheet.getRow(1);
  const headers: string[] = [];
  for (let index = 1; index <= headerRow.cellCount; index += 1) {
    headers.push(normalize(textOf(headerRow.getCell(index))).replace(/[,，]+$/, ''));
  }
  for (const required of [AMOUNT_HEADER, PRODUCT_HEADER]) {
    if (headers.filter((header) => header === required).length !== 1) throw new Error(`表头必须包含且仅包含一列：${required}`);
  }
  if (headers.filter((header) => header === SHOP_HEADER).length > 1) throw new Error('店铺名称列重复');
  const amountCol = headers.indexOf(AMOUNT_HEADER) + 1;
  const productCol = headers.indexOf(PRODUCT_HEADER) + 1;
  const shopCol = headers.indexOf(SHOP_HEADER) + 1;
  const rows: ImportRow[] = [];
  sheet.eachRow((row, rowNumber) => {
    if (rowNumber === 1) return;
    const amountCell = row.getCell(amountCol); const productCell = row.getCell(productCol);
    const shopCell = shopCol > 0 ? row.getCell(shopCol) : undefined;
    if (isBlank(amountCell) && isBlank(productCell) && (!shopCell || isBlank(shopCell))) return;
    if (rows.length >= MAX_ROWS) throw new Error('最多支持 50,000 行，请拆分文件');
    rows.push({
      row: rowNumber,
      // Merged slave cells expose the master value in ExcelJS, while the
      // server's openpyxl path sees them as empty — keep the two paths aligned.
      shopName: !shopCell || isBlank(shopCell) ? '' : normalize(textOf(shopCell)),
      spuId: isBlank(productCell) ? '' : normalize(textOf(productCell)),
      spuIdKind: kindOf(productCell),
      amount: isBlank(amountCell) ? null : normalize(textOf(amountCell)),
      amountKind: kindOf(amountCell),
    });
  });
  if (!rows.length) throw new Error('工作表没有数据');
  return { rows };
}
