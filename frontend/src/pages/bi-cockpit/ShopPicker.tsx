import { Label, ListBox, Select } from '@heroui/react';
import { displayShopName } from '../../shared/shop-name';
import type { ShopOption } from './contracts';

export default function ShopPicker({ shops, shopPk, onChange }: {
  shops: ShopOption[];
  shopPk: number | null;
  onChange: (value: number | null) => void;
}) {
  return <Select
    className="min-w-56"
    aria-label="店铺"
    value={`shop:${shopPk ?? 'all'}`}
    onChange={(key) => {
      if (typeof key !== 'string') return;
      if (key === 'shop:all') { onChange(null); return; }
      const value = Number(key.slice(5));
      if (Number.isSafeInteger(value) && value > 0) onChange(value);
    }}
  >
    <Label>店铺</Label>
    <Select.Trigger className="h-11 w-full"><Select.Value /><Select.Indicator /></Select.Trigger>
    <Select.Popover><ListBox>
      <ListBox.Item id="shop:all" textValue="全部店铺">全部店铺</ListBox.Item>
      {shopPk !== null && !shops.some((shop) => shop.id === shopPk) && <ListBox.Item id={`shop:${shopPk}`} textValue={`店铺 ${shopPk}`}>{`店铺 ${shopPk}`}</ListBox.Item>}
      {shops.map((shop) => {
        const label = `${displayShopName(shop, shop.shop_id)} · ${shop.region ?? '?'}`;
        return <ListBox.Item key={shop.id} id={`shop:${shop.id}`} textValue={label}>{label}</ListBox.Item>;
      })}
    </ListBox></Select.Popover>
  </Select>;
}
