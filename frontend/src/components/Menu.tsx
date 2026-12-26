import * as Radix from '@radix-ui/react-dropdown-menu';
import clsx from 'clsx';
import { Check } from 'lucide-react';
import type { ReactNode } from 'react';

const ITEM =
  'control-size flex items-center gap-2 rounded-sm px-2 outline-none select-none ' +
  'data-[highlighted]:bg-muted data-[disabled]:opacity-60';

type Props = { trigger: ReactNode; align?: 'start' | 'end'; children: ReactNode };

/** `modal={false}`: the modal kind adds a <style> element, which our CSP blocks.
 * Animated only while open: a closing menu that lingers would swallow the next Escape. */
export function Menu({ trigger, align = 'start', children }: Props) {
  return (
    <Radix.Root modal={false}>
      <Radix.Trigger asChild>{trigger}</Radix.Trigger>
      <Radix.Portal>
        <Radix.Content
          align={align}
          sideOffset={4}
          collisionPadding={8}
          className="z-20 data-[state=open]:animate-appear max-h-[70dvh] max-w-[calc(100vw-1rem)] min-w-52 overflow-y-auto rounded-lg border border-border bg-surface p-1 shadow-float"
        >
          {children}
        </Radix.Content>
      </Radix.Portal>
    </Radix.Root>
  );
}

export function MenuItem({
  danger = false,
  ...rest
}: Radix.DropdownMenuItemProps & { danger?: boolean }) {
  return <Radix.Item {...rest} className={clsx(ITEM, danger && 'text-danger')} />;
}

export function MenuLabel({ children }: { children: ReactNode }) {
  return <Radix.Label className="px-2 py-1.5 text-xs text-text-2">{children}</Radix.Label>;
}

export function MenuSeparator() {
  return <Radix.Separator className="my-1 h-px bg-border" />;
}

type Choice<T extends string> = { value: T; label: string };

export function MenuChoices<T extends string>({
  label,
  value,
  choices,
  onChange,
}: {
  label: string;
  value: T;
  choices: readonly Choice<T>[];
  onChange: (value: T) => void;
}) {
  return (
    <Radix.RadioGroup aria-label={label} value={value} onValueChange={(v) => onChange(v as T)}>
      {choices.map((choice) => (
        <Radix.RadioItem key={choice.value} value={choice.value} className={ITEM}>
          <span className="min-w-0 flex-1 truncate">{choice.label}</span>
          <Radix.ItemIndicator>
            <Check aria-hidden className="size-4 text-accent-text" />
          </Radix.ItemIndicator>
        </Radix.RadioItem>
      ))}
    </Radix.RadioGroup>
  );
}
