import clsx from 'clsx';
import { LoaderCircle } from 'lucide-react';
import type { ComponentProps, MouseEvent, ReactNode } from 'react';

const VARIANTS = {
  // The border is seen only with the high-contrast colours of the system, which remove the filling.
  primary:
    'border border-transparent bg-accent text-on-accent not-aria-disabled:hover:bg-accent-hover',
  secondary: 'border border-control bg-surface not-aria-disabled:hover:bg-muted',
  ghost: 'not-aria-disabled:hover:bg-muted',
  danger: 'border border-danger bg-surface text-danger not-aria-disabled:hover:bg-danger-bg',
};

/** An inactive button keeps the focus and can still be found with the keyboard. With `disabled`, a
 * button that turns inactive when it is pressed would lose the focus. */
function activity(inactive: boolean | undefined, onClick: ComponentProps<'button'>['onClick']) {
  if (!inactive) return { onClick };
  // Also stops a form from being sent, by click or by Enter in a field.
  const prevent = (event: MouseEvent) => event.preventDefault();
  return { 'aria-disabled': true, onClick: prevent };
}

type Props = ComponentProps<'button'> & {
  variant?: keyof typeof VARIANTS;
  /** Blocks further clicks and shows a spinner. The label stays, so the name does not change. */
  busy?: boolean;
};

const BASE =
  'control-size inline-flex items-center justify-center gap-2 rounded-md text-sm font-medium whitespace-nowrap ' +
  'transition-colors duration-150 aria-disabled:opacity-60';

export function Button({
  variant = 'secondary',
  busy = false,
  disabled,
  className,
  children,
  onClick,
  ...rest
}: Props) {
  return (
    <button
      type="button"
      {...rest}
      {...activity(disabled || busy, onClick)}
      aria-busy={busy || undefined}
      className={clsx(BASE, 'px-3', VARIANTS[variant], className)}
    >
      {busy && <LoaderCircle aria-hidden className="size-4 animate-spin" />}
      {children}
    </button>
  );
}

type IconProps = ComponentProps<'button'> & { label: string; icon: ReactNode };

/** A square button. `label` is its name for screen readers and its tooltip. */
export function IconButton({ label, icon, className, disabled, onClick, ...rest }: IconProps) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      {...rest}
      {...activity(disabled, onClick)}
      className={clsx(
        BASE,
        'aspect-square text-text-2 not-aria-disabled:hover:bg-muted not-aria-disabled:hover:text-text',
        className,
      )}
    >
      {icon}
    </button>
  );
}
