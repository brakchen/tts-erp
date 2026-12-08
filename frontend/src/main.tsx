import 'vite/modulepreload-polyfill';
import './styles.css';
import { Alert, Button, buttonVariants } from '@heroui/react';
import { Component, Suspense, lazy, useEffect, useMemo, useRef, useState, type ComponentType, type ReactElement, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import AppShell from './app/AppShell';
import SessionActions from './app/SessionActions';
import { pageLoader } from './app/page-loader';
import { RouterProvider, useRouter } from './app/router';
import { readBootstrap } from './bootstrap';
import MessagePage from './pages/message';
import type { FrontendBootstrap, PageProps } from './shared/contracts';
import PageSkeleton from './shared/PageSkeleton';
import { hasPendingLeave } from './shared/leave-guard';
import { setUnauthorizedHandler } from './shared/api/client';
import { pathFor } from './shared/api/paths';

function StartupFailure() {
  return <div className="p-6"><Alert status="danger"><Alert.Content>
    <Alert.Title>页面加载失败</Alert.Title>
    <Alert.Description>请刷新页面；如仍失败，请联系管理员核对前端发布版本。</Alert.Description>
    <Button onPress={() => window.location.reload()}>刷新页面</Button>
  </Alert.Content></Alert></div>;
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

/** The status region stays mounted outside Suspense so the loading announcement
 * is never lost when the fallback is replaced by the resolved page. */
function PageRegion({ children }: { children: ReactNode }) {
  const [pending, setPending] = useState(false);
  return <>
    <p role="status" className="sr-only">{pending ? '正在加载页面…' : ''}</p>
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
  const locationKey = router.locationKey;
  // The visible page id follows the route; the rest of the bootstrap stays server-owned.
  const derived = useMemo(() => ({ ...bootstrap, pageId }), [bootstrap, pageId]);
  const fullscreen = pageId === 'login' || pageId === 'message' || pageId === 'oauth-onboard';
  const title = pageTitle(bootstrap, pageId);
  const Page = useMemo<ComponentType<PageProps>>(() => {
    if (pageId === 'message') return MessagePage;
    try {
      return lazyPage(pageId);
    } catch {
      return StartupFailure;
    }
  }, [pageId]);
  const rendered = useRef(locationKey);

  useEffect(() => {
    if (!title) return;
    document.title = `${title} · tts-erp`;
    // A new location starts at the top; the first render keeps the server page.
    if (rendered.current !== locationKey) {
      rendered.current = locationKey;
      window.scrollTo(0, 0);
    }
  }, [title, locationKey]);

  if (!title) return <StartupFailure />;

  return (
    <RenderBoundary fallback={pageId === 'message' ? <CompletedMessageFailure bootstrap={bootstrap} /> : undefined}>
      <AppShell bootstrap={derived} title={title} layout={fullscreen ? 'fullscreen' : 'workspace'} actions={fullscreen ? undefined : <SessionActions rootPath={bootstrap.rootPath} />}>
        <PageRegion><Page key={locationKey} bootstrap={derived} /></PageRegion>
      </AppShell>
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
  const title = pageTitle(bootstrap, bootstrap.pageId);
  if (!title) throw new Error('当前页面不在服务端导航目录中');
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
  document.title = `${title} · tts-erp`;
  root.render(<RouterProvider bootstrap={bootstrap} options={{ fallback: () => hasPendingLeave() }}><App bootstrap={bootstrap} /></RouterProvider>);
} catch {
  root.render(<StartupFailure />);
}
