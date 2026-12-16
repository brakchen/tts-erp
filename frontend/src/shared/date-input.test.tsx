import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { openDatePicker } from './date-input';

it('opens the native picker without preventing manual date input', () => {
  const change = vi.fn();
  render(<input aria-label="TEST_date" type="date" onClick={openDatePicker} onChange={change} />);
  const input = screen.getByLabelText('TEST_date') as HTMLInputElement;
  input.showPicker = vi.fn();
  fireEvent.click(input);
  expect(input.showPicker).toHaveBeenCalledOnce();
  fireEvent.change(input, { target: { value: '2026-12-14' } });
  expect(change).toHaveBeenCalledOnce();
});

it('keeps the native input usable when showPicker is unavailable', () => {
  render(<input aria-label="TEST_date" type="date" onClick={openDatePicker} />);
  const input = screen.getByLabelText('TEST_date');
  expect(() => fireEvent.click(input)).not.toThrow();
});
