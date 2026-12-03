// 「导出产品 ID」只把页面上已经呈现的 spu_id 原样写进单列 xlsx：不做聚合、去重口径
// 或任何业务计算（根 AGENTS.md「Frontend calculation boundary」）；去重只处理用户
// 勾选产生的重复项，属于同一份展示数据的整理。
// ExcelJS 4.4.0（MIT，https://github.com/exceljs/exceljs）已是本项目依赖
// （manual-costs 导入解析在用），这里按需动态 import，只为一次导出加载该 chunk。
const SHEET_NAME = 'SPU ID';
const HEADER = 'SPU ID';
const XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';

type ExcelJSModule = typeof import('exceljs');

/** 去掉空白项与重复 ID，保留用户勾选顺序。 */
export function uniqueSpuIds(ids: readonly string[]): string[] {
  const seen = new Set<string>(); const output: string[] = [];
  for (const raw of ids) { const id = raw.trim(); if (!id || seen.has(id)) continue; seen.add(id); output.push(id); }
  return output;
}

/** 生成「一列产品 ID」的 xlsx 字节；没有可导出的 ID 时抛错，由调用方决定提示方式。 */
export async function buildSpuIdBuffer(ids: readonly string[]): Promise<Uint8Array> {
  const unique = uniqueSpuIds(ids);
  if (unique.length === 0) throw new Error('请先勾选要导出的产品 ID');
  // SAFETY: this is the pinned ExcelJS 4.4.0 module, not external data. Vite's
  // CommonJS interop may expose it as a default export or a module namespace.
  const loaded = (await import('exceljs')) as unknown as { default?: ExcelJSModule };
  // SAFETY: without a CommonJS default wrapper, loaded is the pinned module namespace itself.
  const ExcelJS = loaded.default ?? (loaded as unknown as ExcelJSModule);
  const workbook = new ExcelJS.Workbook();
  const sheet = workbook.addWorksheet(SHEET_NAME);
  sheet.columns = [{ header: HEADER, key: 'spu_id', width: 28 }];
  for (const id of unique) sheet.addRow({ spu_id: id });
  // 整列按文本格式，避免长数字 ID 被 Excel 当成数值后再科学计数或丢精度。
  for (let index = 2; index <= unique.length + 1; index += 1) sheet.getCell(`A${index}`).numFmt = '@';
  const buffer = await workbook.xlsx.writeBuffer();
  // SAFETY: ExcelJS types Buffer as ArrayBuffer, while its browser stream returns
  // Buffer/Uint8Array bytes. Uint8Array copies either representation into owned bytes.
  return new Uint8Array(buffer as unknown as ArrayBuffer);
}

/** 生成「一列产品 ID」的 xlsx 文件体。 */
export async function buildSpuIdWorkbook(ids: readonly string[]): Promise<Blob> {
  // SAFETY: buildSpuIdBuffer creates an owned Uint8Array, never a SharedArrayBuffer
  // view. Its bytes satisfy BlobPart despite the broader typed-array declaration.
  return new Blob([(await buildSpuIdBuffer(ids)) as unknown as BlobPart], { type: XLSX_MIME });
}

/** 文件名里不保留路径分隔符与空白，避免不同系统下被截断或落到别的目录。 */
export function spuIdFileName(shopLabel: string, day: string, count: number): string {
  const safe = shopLabel.trim().replace(/[\\/:*?"<>|\s]+/g, '-').replace(/^-+|-+$/g, '') || 'shop';
  return `spu-ids-${safe}-${day}-${count}.xlsx`;
}

export function downloadFile(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url; anchor.download = name; anchor.rel = 'noopener'; anchor.style.display = 'none';
  document.body.append(anchor); anchor.click(); anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}
