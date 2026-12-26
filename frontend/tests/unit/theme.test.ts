import { readFileSync } from 'node:fs';

import { act, renderHook } from '@testing-library/react';
import { expect, test, vi } from 'vitest';

import { useTheme } from '../../src/lib/theme';

const root = document.documentElement;
const early = () => new Function(readFileSync('public/theme.js', 'utf8'))();

test('the choice is applied, kept, and used by the early script', () => {
  const { result } = renderHook(() => useTheme());
  expect(result.current[0]).toBe('system');
  act(() => result.current[1]('dark'));
  expect(root.dataset.theme).toBe('dark');

  delete root.dataset.theme; // reload
  early();
  expect(root.dataset.theme).toBe('dark');
  expect(renderHook(() => useTheme()).result.current[0]).toBe('dark');

  act(() => result.current[1]('system'));
  expect(root.dataset.theme).toBeUndefined();
  expect(localStorage).toHaveLength(0);
});

test('an unknown stored value and blocked storage fall back to the system theme', () => {
  localStorage.setItem('patramiq.theme', 'x" onload="');
  early();
  expect(root.dataset.theme).toBeUndefined();

  const blocked = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
    throw new DOMException('denied', 'SecurityError');
  });
  early();
  expect(renderHook(() => useTheme()).result.current[0]).toBe('system');
  blocked.mockRestore();
});
