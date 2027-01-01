import { createRequire } from 'node:module';
import { populateGlobal, type Environment } from 'vitest/runtime';

// Adapted from Vitest 5.0.5's jsdom environment (MIT), with a per-worker window
// cache: https://github.com/vitest-dev/vitest/blob/v5.0.5/packages/vitest/src/runtime/environments/jsdom.ts
const NativeBlob = globalThis.Blob;
const NativeFormData = globalThis.FormData;
const NativeRequest = globalThis.Request;
const NativeURL = globalThis.URL;
const require = createRequire(import.meta.url);
type JsdomWindow = Window & typeof globalThis;
type JsdomInstance = {
  window: JsdomWindow;
  reconfigure: (options: { url: string }) => void;
  getInternalVMContext: () => Record<string, unknown>;
};
const { JSDOM } = require('jsdom') as {
  JSDOM: new (html?: string, options?: Record<string, unknown>) => JsdomInstance;
};
let dom: JsdomInstance | undefined;
let getBlobImpl: ((blob: Blob) => any) | undefined;

function blobImplGetter(window: JsdomWindow) {
  for (const id of ['jsdom/lib/generated/idl/utils.js', 'jsdom/lib/jsdom/living/generated/utils.js']) {
    try {
      const { implForWrapper } = require(id);
      if (typeof implForWrapper === 'function') return implForWrapper;
    } catch { /* jsdom 28 moved these generated bindings. */ }
  }
  const implSymbol = Object.getOwnPropertySymbols(new window.Blob())[0];
  return (blob: Blob) => (blob as any)[implSymbol];
}

function patchEventTarget(window: JsdomWindow) {
  const target = window as any;
  const controllers = new WeakMap<AbortSignal, AbortController>();
  const JsdomAbortController = window.AbortController;
  const original = target.EventTarget.prototype.addEventListener;
  target.EventTarget.prototype.addEventListener = function (type: string, callback: any, options: any) {
    if (typeof options === 'object' && options?.signal != null) {
      const { signal, ...rest } = options;
      if (!(signal instanceof window.AbortSignal)) {
        let controller = controllers.get(signal);
        if (!controller) {
          controller = new JsdomAbortController();
          signal.addEventListener('abort', () => controller!.abort(signal.reason));
          controllers.set(signal, controller);
        }
        const active = controller;
        return original.call(this, type, callback, { ...rest, signal: active.signal });
      }
    }
    return original.call(this, type, callback, options);
  };
  return () => { target.EventTarget.prototype.addEventListener = original; };
}

function patchWindowErrors(window: JsdomWindow) {
  const target = window as any;
  let userErrorListenerCount = 0;
  const throwUnhandledError = (event: ErrorEvent) => {
    if (userErrorListenerCount === 0 && event.error != null) {
      event.preventDefault();
      process.emit('uncaughtException', event.error);
    }
  };
  const add = target.addEventListener.bind(target);
  const remove = target.removeEventListener.bind(target);
  target.addEventListener('error', throwUnhandledError);
  target.addEventListener = function (...args: any[]) {
    if (args[0] === 'error') userErrorListenerCount += 1;
    return add(...args);
  };
  target.removeEventListener = function (...args: any[]) {
    if (args[0] === 'error' && userErrorListenerCount) userErrorListenerCount -= 1;
    return remove(...args);
  };
  return () => { target.removeEventListener('error', throwUnhandledError); };
}

function makeCompatBlob(blob: Blob) {
  const impl = getBlobImpl!(blob);
  if (!impl) throw new TypeError('Cannot read a jsdom Blob');
  return new NativeBlob([impl._bytes ?? impl._buffer], { type: blob.type });
}

function makeCompatFormData(formData: FormData) {
  const result = new NativeFormData();
  formData.forEach((value, key) => {
    result.append(key, value instanceof dom!.window.Blob ? makeCompatBlob(value as Blob) : value);
  });
  return result;
}

function installCompat(global: any) {
  global.Request = class Request extends NativeRequest {
    constructor(input: RequestInfo | URL, init?: RequestInit) {
      if (init?.body instanceof dom!.window.Blob) super(input, { ...init, body: makeCompatBlob(init.body as Blob) });
      else if (init?.body instanceof dom!.window.FormData) super(input, { ...init, body: makeCompatFormData(init.body as FormData) });
      else super(input, init);
    }
  };
  global.URL = class URL extends NativeURL {
    static createObjectURL(blob: Blob) {
      return NativeURL.createObjectURL(blob instanceof dom!.window.Blob ? makeCompatBlob(blob) : blob);
    }
  };
}

function getDom(options: Record<string, any>) {
  if (!dom) {
    dom = new JSDOM('<!DOCTYPE html>', {
      pretendToBeVisual: true,
      runScripts: 'dangerously',
      url: 'http://localhost:3000',
      ...options.jsdom,
    });
    getBlobImpl = blobImplGetter(dom.window);
    dom.window.Buffer = Buffer;
    for (const name of ['structuredClone', 'BroadcastChannel', 'MessageChannel', 'MessagePort', 'TextEncoder', 'TextDecoder', 'ReadableStream', 'WritableStream', 'TransformStream']) {
      const value = (globalThis as any)[name];
      if (typeof value !== 'undefined' && typeof (dom.window as any)[name] === 'undefined') (dom.window as any)[name] = value;
    }
    for (const name of ['fetch', 'Response', 'Headers', 'AbortController', 'AbortSignal', 'URLSearchParams']) {
      const value = (globalThis as any)[name];
      if (typeof value !== 'undefined') (dom.window as any)[name] = value;
    }
    const window = dom.window;
    process.once('exit', () => window.close());
  } else {
    dom.reconfigure({ url: 'http://localhost:3000' });
    dom.window.document.head.replaceChildren();
    dom.window.document.body.replaceChildren();
    dom.window.localStorage.clear();
    dom.window.sessionStorage.clear();
  }
  return dom;
}

export default {
  name: 'reused-jsdom',
  viteEnvironment: 'client',
  async setupVM(options: Record<string, any>) {
    const instance = getDom(options);
    const clearEventTarget = patchEventTarget(instance.window);
    const clearWindowErrors = patchWindowErrors(instance.window);
    (instance.window as any).jsdom = instance;
    installCompat(instance.window);
    return {
      getVmContext: () => instance.getInternalVMContext(),
      teardown() {
        clearEventTarget();
        clearWindowErrors();
        delete (instance.window as any).jsdom;
      },
    };
  },
  async setup(global: any, options: Record<string, any>) {
    const instance = getDom(options);
    const clearEventTarget = patchEventTarget(instance.window);
    const { keys, originals } = populateGlobal(global, instance.window, { bindFunctions: true });
    const clearWindowErrors = patchWindowErrors(global);
    global.jsdom = instance;
    installCompat(global);
    return {
      teardown(global: any) {
        clearEventTarget();
        clearWindowErrors();
        delete global.jsdom;
        keys.forEach(key => { Reflect.deleteProperty(global, key); });
        originals.forEach((descriptor, key) => { Object.defineProperty(global, key, descriptor); });
      },
    };
  },
} satisfies Environment;
