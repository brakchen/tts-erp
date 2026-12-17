/**
 * Opt-in size stub for tests that assert virtualized windowing.
 *
 * React Aria's virtualizer reads element sizes to decide which rows and columns
 * to mount. In a test environment react-stately treats `HTMLElement.prototype`
 * as "mocked" as soon as it owns `clientWidth`/`clientHeight`, and then crops
 * to the measured viewport; without own accessors it renders the whole content
 * instead. Installing this stub in a test file therefore makes every
 * `VirtualizedTable` in that file crop to a fixed viewport, while elements
 * outside a `VirtualizedTable` keep jsdom's defaults.
 *
 * Only call this from test files that need windowing assertions: a table that
 * owns its virtualizer (SPU profitability) relies on the unmocked fallback.
 */
const VIRTUAL_TABLE = '[data-erp-virtual-table]';
const VIRTUAL_VIEWPORT_WIDTH = 1200;
const VIRTUAL_VIEWPORT_HEIGHT = 600;
const VIRTUAL_ROW_HEIGHT = 64;

export function stubVirtualTableSizes(): void {
  for (const [name, value] of [
    ['clientWidth', VIRTUAL_VIEWPORT_WIDTH],
    ['clientHeight', VIRTUAL_VIEWPORT_HEIGHT],
    ['scrollWidth', VIRTUAL_VIEWPORT_WIDTH],
    ['scrollHeight', VIRTUAL_ROW_HEIGHT],
  ] as const) {
    const fallback = Object.getOwnPropertyDescriptor(Element.prototype, name)?.get;
    Object.defineProperty(HTMLElement.prototype, name, {
      configurable: true,
      get(this: HTMLElement) {
        if (this.closest(VIRTUAL_TABLE)) return value;
        return fallback ? fallback.call(this) : 0;
      },
    });
  }
}
