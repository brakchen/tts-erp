import { useState } from 'react';
import { Tabs } from '@heroui/react';
import { useRouter } from '../../app/router';
import type { PageProps } from '../../shared/contracts';
import { pathFor } from '../../shared/api/paths';
import BusinessConfigs from './BusinessConfigs';
import InterceptConfigs from '../intercept-configs';

export default function RuntimeConfigs({ bootstrap }: PageProps) {
  const [blocked, setBlocked] = useState(false);
  const router = useRouter();
  const capabilities = bootstrap.pageCapabilities;
  const business = capabilities?.runtimeConfigs === true;
  const intercept = capabilities?.interceptConfigs === true;
  const requested = new URLSearchParams(window.location.search).get('section');
  const selected = intercept && (requested === 'intercept' || !business) ? 'intercept' : 'business';
  if (!bootstrap.roleCapabilities?.readwrite || (!business && !intercept)) return <p>当前没有运行配置的读写权限，请联系管理员。</p>;
  function navigate(key: string) {
    if (blocked || key === selected) return;
    // A pending edit hands the navigation back to the browser, which keeps its own
    // beforeunload prompt. Config/secret plaintext never enters the URL or browser storage.
    const params = new URLSearchParams(); params.set('section', key);
    router.navigate(pathFor(bootstrap.rootPath, `/v2/pages/runtime-configs?${params}`));
  }
  return <div className="erp-page">
    <Tabs selectedKey={selected} onSelectionChange={(key) => navigate(String(key))}>
      <Tabs.ListContainer className="w-fit max-w-full"><Tabs.List aria-label="运行配置分类">
        {business && <Tabs.Tab id="business" isDisabled={blocked && selected !== 'business'}>业务配置<Tabs.Indicator /></Tabs.Tab>}
        {intercept && <Tabs.Tab id="intercept" isDisabled={blocked && selected !== 'intercept'}>拦截配置<Tabs.Indicator /></Tabs.Tab>}
      </Tabs.List></Tabs.ListContainer>
      {business && <Tabs.Panel id="business"><BusinessConfigs bootstrap={bootstrap} onNavigationBlockedChange={setBlocked} /></Tabs.Panel>}
      {intercept && <Tabs.Panel id="intercept"><InterceptConfigs bootstrap={bootstrap} onNavigationBlockedChange={setBlocked} /></Tabs.Panel>}
    </Tabs>
  </div>;
}
