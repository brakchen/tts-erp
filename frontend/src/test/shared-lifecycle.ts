import { toastQueue } from '@heroui/react';
import { afterEach } from 'vitest';

afterEach(() => {
  toastQueue.clear();
  window.history.replaceState(null, '', '/');
  localStorage.clear();
  sessionStorage.clear();
});
