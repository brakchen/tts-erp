import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';

afterEach(() => cleanup());

if (!window.matchMedia) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn((query: string) => {
      const min = query.match(/min-width:\s*(\d+)px/);
      const max = query.match(/max-width:\s*(\d+)px/);
      return {
        matches: (!min || window.innerWidth >= Number(min[1])) && (!max || window.innerWidth <= Number(max[1])),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      };
    }),
  });
}

if (!globalThis.ResizeObserver) {
  globalThis.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}

if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = vi.fn();
}

// React Aria's virtualizer reads element sizes to decide which rows to render.
// In a test environment it falls back to Infinity unless these accessors are
// mocked, which would render every row and defeat virtualization assertions.
// jsdom has no layout, so report a fixed viewport and a fixed row height.
const VIRTUAL_VIEWPORT_WIDTH = 1200;
const VIRTUAL_VIEWPORT_HEIGHT = 600;
const VIRTUAL_ROW_HEIGHT = 64;

for (const [name, value] of [
  ['clientWidth', VIRTUAL_VIEWPORT_WIDTH],
  ['clientHeight', VIRTUAL_VIEWPORT_HEIGHT],
  ['scrollWidth', VIRTUAL_VIEWPORT_WIDTH],
  ['scrollHeight', VIRTUAL_ROW_HEIGHT],
] as const) {
  if (!Object.getOwnPropertyNames(HTMLElement.prototype).includes(name)) {
    Object.defineProperty(HTMLElement.prototype, name, { configurable: true, get: () => value });
  }
}
