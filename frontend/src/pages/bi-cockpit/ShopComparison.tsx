import { useMemo } from 'react';
import type { EChartsOption } from 'echarts';
import ReactEChartsCore from 'echarts-for-react/lib/core';
import * as echarts from 'echarts/core';
import { BarChart } from 'echarts/charts';
import { GridComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import { displayShopName } from '../../shared/shop-name';
import type { CockpitShopRow } from './contracts';
import { chartColors } from './chart-theme';
import { formatCompact, formatInteger, formatMoney, toNumber } from './format';

echarts.use([BarChart, GridComponent, TooltipComponent, CanvasRenderer]);

const VISIBLE_LIMIT = 12;

/** Horizontal GMV bars; clicking a bar stages that shop, and the page queries once 查询 is pressed. */
export default function ShopComparison({ shops, onSelect }: { shops: CockpitShopRow[]; onSelect: (shopPk: number) => void }) {
  const visible = useMemo(() => shops.slice(0, VISIBLE_LIMIT), [shops]);
  const option = useMemo<EChartsOption>(() => {
    const colors = chartColors();
    return {
      animation: false,
      color: [colors.accent],
      grid: { left: 8, right: 24, top: 8, bottom: 8, containLabel: true },
      tooltip: {
        trigger: 'item',
        formatter: (params) => {
          const item = Array.isArray(params) ? params[0] : params;
          const shop = visible[item.dataIndex];
          if (!shop) return '';
          const name = echarts.format.encodeHTML(displayShopName(shop, shop.shop_id));
          return `${name}<br/>GMV ${formatMoney(shop.gmv)}<br/>订单 ${formatInteger(shop.order_count)}<br/>广告 ${formatMoney(shop.ad_spend)}`;
        },
      },
      xAxis: {
        type: 'value',
        axisLabel: { color: colors.muted, formatter: (value) => formatCompact(String(value)) },
        splitLine: { lineStyle: { color: colors.rule } },
      },
      yAxis: {
        type: 'category',
        inverse: true,
        data: visible.map((shop) => displayShopName(shop, shop.shop_id)),
        axisLabel: { color: colors.muted, width: 132, overflow: 'truncate' },
        axisTick: { show: false },
        axisLine: { lineStyle: { color: colors.rule } },
      },
      series: [
        {
          type: 'bar',
          data: visible.map((shop) => toNumber(shop.gmv) ?? 0),
          barMaxWidth: 18,
          itemStyle: { borderRadius: [0, 4, 4, 0] },
        },
      ],
    };
  }, [visible]);

  if (visible.length === 0) return <p>当前范围暂无店铺经营数据</p>;
  return <>
    <div role="img" aria-label={`店铺 GMV 对比，共 ${shops.length} 家`}>
      <ReactEChartsCore
        echarts={echarts}
        option={option}
        notMerge
        opts={{ renderer: 'canvas' }}
        style={{ height: Math.max(180, visible.length * 34), width: '100%' }}
        onEvents={{
          click: (params: { dataIndex: number }) => {
            const shop = visible[params.dataIndex];
            if (shop) onSelect(shop.shop_pk);
          },
        }}
      />
    </div>
    {shops.length > visible.length && <p className="mt-2 text-xs text-muted">共 {shops.length} 家，图中显示 GMV 前 {visible.length} 家；其余可用上方店铺筛选。</p>}
  </>;
}
