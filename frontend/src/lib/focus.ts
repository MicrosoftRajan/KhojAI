/** Safari does not focus a button that is clicked. Dialogs could then not give the focus back, and
 * the keyboard would start again at the top of the page. */
export function focusClickedButtons() {
  document.addEventListener(
    'click',
    ({ target }) => {
      const button = target instanceof Element && target.closest('button');
      // Not if the focus is somewhere else already, for example in the menu that just opened.
      if (button && document.activeElement?.contains(button)) button.focus({ preventScroll: true });
    },
    true,
  );
}

export const focusMain = () => document.getElementById('main')?.focus();
