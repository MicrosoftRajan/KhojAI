import clsx from 'clsx';
import { ChevronDown } from 'lucide-react';
import { useId, type ComponentProps, type ReactNode } from 'react';

const CONTROL =
  'control-size control-text w-full rounded-md border bg-surface px-3 text-text placeholder:text-text-2 ' +
  'disabled:opacity-60 aria-invalid:border-danger';

type Common = { label: string; hint?: ReactNode; error?: string };

function useField({ label, hint, error }: Common) {
  const id = useId();
  const describedBy = clsx(hint && `${id}-hint`, error && `${id}-error`) || undefined;
  return {
    props: { id, 'aria-describedby': describedBy, 'aria-invalid': error ? true : undefined },
    frame: (control: ReactNode) => (
      <div className="flex flex-col gap-1.5">
        <label htmlFor={id} className="font-medium">
          {label}
        </label>
        {control}
        {hint && (
          <p id={`${id}-hint`} className="text-xs text-text-2">
            {hint}
          </p>
        )}
        {error && (
          <p id={`${id}-error`} role="alert" className="text-xs font-medium text-danger">
            {error}
          </p>
        )}
      </div>
    ),
  };
}

export function TextField({
  label,
  hint,
  error,
  className,
  ...rest
}: Common & ComponentProps<'input'>) {
  const { props, frame } = useField({ label, hint, error });
  return frame(
    <input {...rest} {...props} className={clsx(CONTROL, 'border-control', className)} />,
  );
}

/** Grows with its text where the browser can do that. */
export function TextAreaField({
  label,
  hint,
  error,
  className,
  ...rest
}: Common & ComponentProps<'textarea'>) {
  const { props, frame } = useField({ label, hint, error });
  return frame(
    <textarea
      {...rest}
      {...props}
      className={clsx(
        CONTROL,
        'max-h-40 resize-none border-control py-2 field-sizing-content',
        className,
      )}
    />,
  );
}

/** The browser's own select: accessible, and the native picker on phones. With our own arrow,
 * because Safari gives its own look a fixed height, too low for a finger. */
export function Select({ className, ...rest }: ComponentProps<'select'>) {
  return (
    <span className="relative block">
      <select
        {...rest}
        className={clsx(CONTROL, 'appearance-none truncate border-control pr-8 pl-3', className)}
      />
      <ChevronDown
        aria-hidden
        className="pointer-events-none absolute top-1/2 right-2 size-4 -translate-y-1/2 text-text-2"
      />
    </span>
  );
}

export function SelectField({ label, hint, error, ...rest }: Common & ComponentProps<'select'>) {
  const { props, frame } = useField({ label, hint, error });
  return frame(<Select {...rest} {...props} />);
}
