import { describe, expect, it } from 'vitest';
import { decodeEnumEntries, parseEnumOrder } from './enum-map';

describe('enum runtime payload display adapter', () => {
  it('preserves raw unicode values and parses only bounded order metadata', () => {
    expect(decodeEnumEntries('{"entries":[{"enumType":"TEST_custom","enumValue":" TEST_ĐƠN ","labelZh":"原始标签","sortOrder":2147483647}]}')).toEqual([{ enumType: 'TEST_custom', enumValue: ' TEST_ĐƠN ', labelZh: '原始标签', sortOrder: 2147483647 }]);
  });
  it.each(['-1', '1.2', '2147483648', '9007199254740993', 'true', ''])('rejects invalid display order %s', (value) => {
    expect(() => parseEnumOrder(value)).toThrow();
  });
  it('does not silently discard unknown payload fields', () => {
    expect(() => decodeEnumEntries('{"entries":[],"TEST_extra":true}')).toThrow();
    expect(() => decodeEnumEntries('{"entries":[{"enumType":"TEST_type","enumValue":"TEST_value","labelZh":"TEST_label","sortOrder":0,"TEST_extra":true}]}')).toThrow();
  });
});
