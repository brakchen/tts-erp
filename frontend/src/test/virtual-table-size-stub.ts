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
import { afterAll } from 'vitest';

const VIRTUAL_TABLE = '[data-erp-virtual-table]';
const VIRTUAL_VIEWPORT_WIDTH = 1200;
const VIRTUAL_VIEWPORT_HEIGHT = 600;
const VIRTUAL_ROW_HEIGHT = 64;

let restore: (() => void) | undefined;
afterAll(() => restore?.());

export interface VirtualTableSizeOptions {
  /** Viewport width in px; defaults to 1200. */
  viewportWidth?: number;
  /** Viewport height in px; defaults to 600. */
  viewportHeight?: number;
  /** Row height in px reported through scrollHeight; defaults to 64. */
  rowHeight?: number;
}

/**
 * React Aria crops the virtualizer's visible rect to the smaller of the scroll
 * view and the window viewport, so a table wider than the viewport never mounts
 * its right-hand columns and a width assertion on them cannot find them. Passing
 * `viewportWidth` therefore widens the jsdom window as well; without it the
 * columns stay cropped at the default viewport.
 */
export function stubVirtualTableSizes(options: VirtualTableSizeOptions = {}): void {
  if (restore) return;
  const saved = new Map<object, Map<string, PropertyDescriptor | undefined>>();
  const replace = (owner: object, name: string, descriptor: PropertyDescriptor) => {
    if (!saved.has(owner)) saved.set(owner, new Map());
    saved.get(owner)!.set(name, Object.getOwnPropertyDescriptor(owner, name));
    Object.defineProperty(owner, name, descriptor);
  };
  restore = () => {
    for (const [owner, descriptors] of saved) {
      for (const [name, descriptor] of descriptors) {
        if (descriptor) Object.defineProperty(owner, name, descriptor);
        else Reflect.deleteProperty(owner, name);
      }
    }
  };
  const width = options.viewportWidth ?? VIRTUAL_VIEWPORT_WIDTH;
  const height = options.viewportHeight ?? VIRTUAL_VIEWPORT_HEIGHT;
  const rowHeight = options.rowHeight ?? VIRTUAL_ROW_HEIGHT;
  if (options.viewportWidth !== undefined) {
    replace(window, 'innerWidth', { configurable: true, writable: true, value: width });
  }
  if (options.viewportHeight !== undefined) {
    replace(window, 'innerHeight', { configurable: true, writable: true, value: height });
  }
  for (const [name, value] of [
    ['clientWidth', width],
    ['clientHeight', height],
    ['scrollWidth', width],
    ['scrollHeight', rowHeight],
  ] as const) {
    const fallback = Object.getOwnPropertyDescriptor(Element.prototype, name)?.get;
    replace(HTMLElement.prototype, name, {
      configurable: true,
      get(this: HTMLElement) {
        if (this.closest(VIRTUAL_TABLE)) return value;
        return fallback ? fallback.call(this) : 0;
      },
    });
  }
}
