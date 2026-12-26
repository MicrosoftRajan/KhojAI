import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, test, vi } from 'vitest';

import { Badge } from '../../src/components/Badge';
import { Button } from '../../src/components/Button';
import { Evidence } from '../../src/components/Evidence';
import { SelectField, TextField } from '../../src/components/Field';
import { Notice } from '../../src/components/Notice';
import { ToastProvider } from '../../src/components/ToastProvider';
import { useToast } from '../../src/components/toast';
import { langOf } from '../../src/lib/language';

afterEach(() => vi.useRealTimers());

test('a busy button keeps its name and cannot be pressed again', async () => {
  const onClick = vi.fn();
  render(
    <Button busy onClick={onClick}>
      Save
    </Button>,
  );
  const button = screen.getByRole('button', { name: 'Save' });
  await userEvent.click(button);
  expect(button).toHaveAttribute('aria-disabled', 'true');
  expect(button).toHaveAttribute('aria-busy', 'true');
  expect(onClick).not.toHaveBeenCalled();
});

test('buttons do not submit a form unless asked to', () => {
  render(<Button>Cancel</Button>);
  expect(screen.getByRole('button')).toHaveAttribute('type', 'button');
});

test('fields connect their label, hint and error', () => {
  render(
    <>
      <TextField label="Email" hint="Work address" error="Enter an email" />
      <SelectField label="Language">
        <option>English</option>
      </SelectField>
    </>,
  );
  const email = screen.getByLabelText('Email');
  expect(email).toHaveAccessibleDescription('Work address Enter an email');
  expect(email).toBeInvalid();
  expect(screen.getByLabelText('Language')).toBeValid();
});

test('only a danger notice interrupts', () => {
  const { rerender } = render(<Notice title="Saved" />);
  expect(screen.queryByRole('alert')).toBeNull();
  rerender(<Notice tone="danger" title="Failed" />);
  expect(screen.getByRole('alert')).toHaveTextContent('Failed');
});

test('markup in untrusted text stays text', () => {
  const text = '<img src=x onerror=alert(1)> [a](javascript:alert(1)) **b**';
  const { container } = render(
    <>
      <Evidence>{text}</Evidence>
      <Badge>{text}</Badge>
      <Notice title={text} />
    </>,
  );
  expect(screen.getAllByText(text)).toHaveLength(3);
  expect(container.querySelector('img, a, strong')).toBeNull();
});

function Toaster() {
  const toast = useToast();
  return (
    <>
      <button onClick={() => toast('Renamed')}>ok</button>
      <button onClick={() => toast('Not deleted', 'danger')}>bad</button>
    </>
  );
}

test('confirmations disappear, except while in use; errors stay until closed', () => {
  vi.useFakeTimers();
  render(
    <ToastProvider>
      <Toaster />
    </ToastProvider>,
  );
  fireEvent.click(screen.getByText('ok'));
  fireEvent.click(screen.getByText('bad'));
  expect(screen.getByRole('status')).toHaveTextContent('Renamed');

  const card = screen.getByText('Renamed').parentElement!;
  fireEvent.mouseEnter(card);
  act(() => vi.advanceTimersByTime(60_000));
  expect(screen.getByText('Renamed')).toBeInTheDocument();
  fireEvent.mouseLeave(card);
  act(() => vi.advanceTimersByTime(6_000));
  expect(screen.queryByText('Renamed')).toBeNull();

  expect(screen.getByText('Not deleted')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
  expect(screen.queryByText('Not deleted')).toBeNull();
});

test('the language of a text is told by its letters', () => {
  expect(langOf('यात्रा और अवकाश नियम.pdf')).toBe('hi');
  expect(langOf('Leave policy (अवकाश).pdf')).toBeUndefined();
  expect(langOf('12 / 2024')).toBeUndefined();
});

test('an inactive button keeps the focus and does not send its form', async () => {
  const submit = vi.fn((event: SubmitEvent) => event.preventDefault());
  const { container } = render(
    <form>
      <input aria-label="Name" />
      <Button type="submit" disabled>
        Save
      </Button>
    </form>,
  );
  container.querySelector('form')!.addEventListener('submit', submit);
  const user = userEvent.setup();
  await user.type(screen.getByLabelText('Name'), 'x{Enter}');
  await user.click(screen.getByRole('button', { name: 'Save' }));
  expect(submit).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Save' })).toHaveFocus();
});

test('the error of a field is announced', () => {
  render(<TextField label="Email" error="Not an address" />);
  expect(screen.getByRole('alert')).toHaveTextContent('Not an address');
  expect(screen.getByLabelText('Email')).toHaveAccessibleDescription('Not an address');
});
