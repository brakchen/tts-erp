import { useEffect, useState } from 'react';
import type { PageProps } from '../../shared/contracts';
import CreateGeneration from './CreateGeneration';
import DownloadManagement from './DownloadManagement';
import GenerationManagement from './GenerationManagement';
import QualityManagement from './QualityManagement';
import './outfit-video.css';

const sections = [
  { id: 'create', label: '创建生成', description: '素材与生成计划' },
  { id: 'generation', label: '生成管理', description: '批次、任务与 GPU 资源' },
  { id: 'quality', label: '质检管理', description: '机器结论与证据' },
  { id: 'downloads', label: '内容下载', description: 'Google Drive 与 ZIP' },
] as const;

type Section = typeof sections[number]['id'];

function currentSection(): Section {
  const id = window.location.hash.slice(1);
  return sections.some((section) => section.id === id) ? id as Section : 'create';
}

export default function OutfitVideo({ bootstrap }: PageProps) {
  const root = bootstrap.rootPath;
  const canWrite = bootstrap.roleCapabilities?.readwrite === true;
  const [section, setSection] = useState<Section>(currentSection);
  const activeIndex = sections.findIndex((item) => item.id === section);

  useEffect(() => {
    const update = () => setSection(currentSection());
    window.addEventListener('hashchange', update);
    return () => window.removeEventListener('hashchange', update);
  }, []);

  return <div className="erp-page ov-page">
    <nav className="ov-workspace-nav" aria-label="换装视频工作区">
      <ol className="ov-flow">
        {sections.map((item, index) => {
          const current = index === activeIndex;
          const state = current ? 'current' : index < activeIndex ? 'done' : 'upcoming';
          return <li className={`ov-flow-node is-${state}`} key={item.id}>
            <a className="ov-flow-link" href={`#${item.id}`} aria-current={current ? 'page' : undefined}>
              <span className="ov-flow-number" aria-hidden="true">{state === 'done' ? '✓' : String(index + 1).padStart(2, '0')}</span>
              <span className="ov-flow-copy"><strong>{item.label}</strong><small>{item.description}</small></span>
            </a>
          </li>;
        })}
      </ol>
    </nav>
    {section === 'create' && <CreateGeneration root={root} canWrite={canWrite} />}
    {section === 'generation' && <GenerationManagement root={root} canWrite={canWrite} />}
    {section === 'quality' && <QualityManagement root={root} />}
    {section === 'downloads' && <DownloadManagement root={root} canWrite={canWrite} />}
  </div>;
}
