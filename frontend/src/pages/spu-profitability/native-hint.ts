let supportPromise: Promise<void> | undefined;

function installHintFallback() {
  const probe = document.createElement('div');
  probe.popover = 'hint';
  if (probe.popover === 'hint') return;
  document.addEventListener('beforetoggle', event => {
    const target = event.target;
    if (!(target instanceof HTMLElement) || target.getAttribute('popover') !== 'hint') return;
    const trigger = document.querySelector(`[popovertarget="${CSS.escape(target.id)}"]`);
    if ((event as ToggleEvent).newState === 'open' && trigger) target.popover = 'auto';
  }, true);
}

export function ensureNativeHintSupport() {
  if (!supportPromise) {
    supportPromise = (async () => {
      if (!Object.hasOwn(HTMLElement.prototype, 'popover')) await import('@oddbird/popover-polyfill');
      installHintFallback();
      if (!('interestForElement' in HTMLButtonElement.prototype)) await import('interestfor');
      if (typeof CSS.supports === 'function' && !CSS.supports('anchor-name: --a')) {
        await import('@oddbird/css-anchor-positioning');
      }
    })().catch(error => {
      supportPromise = undefined;
      throw error;
    });
  }
  return supportPromise;
}
