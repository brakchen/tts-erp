import 'vite/modulepreload-polyfill';
import './styles.css';
import { Alert, Button, buttonVariants, toast } from '@heroui/react';
import { Component, Suspense, lazy, useEffect, useMemo, useRef, useState, type ComponentType, type ReactElement, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import AppShell from './app/AppShell';
import SessionActions from './app/SessionActions';
import { pageLoader, startupRecovery } from './app/page-loader';
import { RouterProvider, useRouter } from './app/router';
import { readBootstrap } from './bootstrap';
import MessagePage from './pages/message';
import type { FrontendBootstrap, PageProps } from './shared/contracts';
import { ReadToast } from './shared/read-toast';
import PageSkeleton from './shared/PageSkeleton';
import { hasPendingLeave } from './shared/leave-guard';
import { setUnauthorizedHandler } from './shared/api/client';
import { pathFor } from './shared/api/paths';

/** Bootstrap itself is unreadable, so no shell can render; keep one centered alert. */
function StartupFailure() {
  return <div className="flex min-h-dvh items-center justify-center p-6"><div className="w-full max-w-md"><Alert status="danger"><Alert.Content>
    <Alert.Title>页面加载失败</Alert.Title>
    <Alert.Description>请刷新页面；如仍失败，请联系管理员核对前端发布版本。</Alert.Description>
    <Button onPress={() => startupRecovery.reload()}>刷新页面</Button>
  </Alert.Content></Alert></div></div>;
}

const failureToast = {
  title: '页面加载失败',
  description: '请刷新页面重试；如仍失败，请联系管理员核对前端发布版本。',
};

function useFailureToast() {
  useEffect(() => {
    const id = toast.danger(failureToast.title, {
      description: failureToast.description,
      timeout: 0,
      actionProps: { children: '刷新页面', onPress: () => startupRecovery.reload() },
    });
    return () => { toast.close(id); };
  }, []);
}

/** In-shell failure: the chrome stays, the skeleton holds the content area. */
function DegradedContent() {
  useFailureToast();
  return <PageSkeleton />;
}

/** Single AppShell call site: the live page and the degraded fallback share it,
 * keeping the shell's single-owner contract testable. */
function WorkspaceShell({ bootstrap, title, fullscreen = false, actions, children }: {
  bootstrap: FrontendBootstrap; title: string; fullscreen?: boolean;
  actions?: ReactNode; children: ReactNode;
}): ReactElement {
  return <AppShell bootstrap={bootstrap} title={title} layout={fullscreen ? 'fullscreen' : 'workspace'} actions={actions}>{children}</AppShell>;
}

/** Whole-tree failure with a readable bootstrap: rebuild the shell around the skeleton. */
function DegradedPage({ bootstrap, title, fullscreen = false }: { bootstrap: FrontendBootstrap; title?: string; fullscreen?: boolean }) {
  return <WorkspaceShell bootstrap={bootstrap} title={title ?? '页面加载失败'} fullscreen={fullscreen}>
    <DegradedContent />
  </WorkspaceShell>;
}

/** A completed single-use result stays readable if its enhanced view fails. */
function CompletedMessageFailure({ bootstrap }: PageProps) {
  const data = bootstrap.pageData;
  if (data?.kind !== 'message') return <StartupFailure />;
  return <div className="mx-auto max-w-3xl space-y-4 p-6">
    <Alert status={data.tone}><Alert.Content>
      <Alert.Title>{data.title}</Alert.Title><Alert.Description>{data.message}</Alert.Description>
    </Alert.Content></Alert>
    <p>结果已处理，页面展示遇到问题。请根据上方结果继续操作。</p>
    {data.authorization && <div className="space-y-3">
      <p>链接有效至 {data.authorization.expiresAt}，仅可使用一次。</p>
      <p className="break-all"><code>{data.authorization.url}</code></p>
      <a className={buttonVariants()} href={data.authorization.url} target="_blank" rel="noopener noreferrer">打开授权页面</a>
    </div>}
    {data.sections.map((section, index) => <section key={index}><h2>{section.title}</h2>
      <dl>{section.facts.map((fact, factIndex) => <div key={factIndex}>
        <dt>{fact.label}</dt><dd className="break-all">{fact.value}</dd>
      </div>)}</dl>
    </section>)}
    <a className={buttonVariants({ variant: 'secondary' })} href={pathFor(bootstrap.rootPath, '/v2/pages/shops')}>前往店铺注册台</a>
    {data.action === 'login' && <a className={buttonVariants({ variant: 'secondary' })} href={pathFor(bootstrap.rootPath, '/v2/auth/login')}>返回登录页</a>}
  </div>;
}

class RenderBoundary extends Component<{children: ReactNode; fallback?: ReactNode}, {failed: boolean}> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch() { console.error('Frontend render failed; check the release assets.'); }
  render() { return this.state.failed ? this.props.fallback ?? <StartupFailure /> : this.props.children; }
}

/** The toast controller stays mounted outside Suspense so the loading announcement
 * is never lost when the fallback is replaced by the resolved page. */
function PageRegion({ children }: { children: ReactNode }) {
  const [pending, setPending] = useState(false);
  return <>
    <ReadToast loading={pending} title="正在加载页面…" />
    <Suspense fallback={<PageSkeleton onPending={setPending} />}>{children}</Suspense>
  </>;
}

/** One lazy component per page id, so switching back reuses the same module. */
const lazyPages = new Map<string, ComponentType<PageProps>>();

function lazyPage(pageId: string): ComponentType<PageProps> {
  const cached = lazyPages.get(pageId);
  if (cached) return cached;
  const component = lazy(pageLoader(pageId));
  lazyPages.set(pageId, component);
  return component;
}

/** The server owns the label; the client only follows the current page id. */
function pageTitle(bootstrap: FrontendBootstrap, pageId: string): string | undefined {
  if (pageId === 'login') return '登录';
  const data = bootstrap.pageData;
  if (data?.kind === 'message') return data.title;
  if (data?.kind === 'oauth-onboard') return '新店接入授权';
  return bootstrap.navigation.find((item) => item.id === pageId)?.label;
}

function App({ bootstrap }: { bootstrap: FrontendBootstrap }): ReactElement {
  const router = useRouter();
  const pageId = router.pageId;
  const renderKey = router.renderKey;
  // The visible page id follows the route; the rest of the bootstrap stays server-owned.
  const derived = useMemo(() => ({ ...bootstrap, pageId }), [bootstrap, pageId]);
  const fullscreen = pageId === 'login' || pageId === 'message' || pageId === 'oauth-onboard';
  const title = pageTitle(bootstrap, pageId);
  const Page = useMemo<ComponentType<PageProps>>(() => {
    if (pageId === 'message') return MessagePage;
    try {
      return lazyPage(pageId);
    } catch {
      return DegradedContent;
    }
  }, [pageId]);
  const rendered = useRef(renderKey);

  useEffect(() => {
    if (!title) return;
    document.title = `${title} · tts-erp`;
    // A new location starts at the top; the first render keeps the server page.
    if (rendered.current !== renderKey) {
      rendered.current = renderKey;
      document.getElementById('erp-page-title')?.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }, [title, renderKey]);

  if (!title) return <DegradedPage bootstrap={derived} fullscreen={fullscreen} />;

  return (
    <RenderBoundary fallback={pageId === 'message' ? <CompletedMessageFailure bootstrap={bootstrap} /> : <DegradedPage bootstrap={derived} title={title} fullscreen={fullscreen} />}>
      <WorkspaceShell bootstrap={derived} title={title} fullscreen={fullscreen} actions={fullscreen ? undefined : <SessionActions rootPath={bootstrap.rootPath} />}>
        <PageRegion><Page key={renderKey} bootstrap={derived} /></PageRegion>
      </WorkspaceShell>
    </RenderBoundary>
  );
}

const mount = document.getElementById('frontend-root') ?? document.body.appendChild(document.createElement('main'));
const root = createRoot(mount);
try {
  const bootstrap = readBootstrap();
  const publicLogin = bootstrap.pageId === 'login';
  const auxiliary = bootstrap.pageId === 'message' || bootstrap.pageId === 'oauth-onboard';
  const fullscreen = publicLogin || auxiliary;
  // A page outside the navigation catalog still boots: App degrades it in-shell.
  const title = pageTitle(bootstrap, bootstrap.pageId);
  // A completed callback/403 result is in the entry bundle. A failed lazy chunk
  // must never clear it or suggest refreshing an already-consumed callback.
  let redirecting = false;
  const disposeUnauthorized = setUnauthorizedHandler(() => {
    if (fullscreen || redirecting) return;
    redirecting = true;
    const next = encodeURIComponent(window.location.pathname + window.location.search);
    window.location.assign(pathFor(bootstrap.rootPath, `/v2/auth/login?next=${next}`));
  });
  import.meta.hot?.dispose(() => { disposeUnauthorized(); root.unmount(); });
  document.title = `${title ?? '页面加载失败'} · tts-erp`;
  root.render(<RouterProvider bootstrap={bootstrap} options={{ fallback: () => hasPendingLeave() }}><App bootstrap={bootstrap} /></RouterProvider>);
  startupRecovery.clearStartupGuard();
} catch {
  root.render(<StartupFailure />);
}
