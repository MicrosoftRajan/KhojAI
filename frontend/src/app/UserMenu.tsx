import { useMutation } from '@tanstack/react-query';
import { CircleUser, LogOut } from 'lucide-react';

import { errorText } from '../api/errorText';
import { session } from '../auth/session';
import { IconButton } from '../components/Button';
import { Menu, MenuChoices, MenuItem, MenuLabel, MenuSeparator } from '../components/Menu';
import { useToast } from '../components/toast';
import { useTheme } from '../lib/theme';

const THEMES = [
  { value: 'system', label: 'Use system theme' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
] as const;

export function UserMenu({ email }: { email?: string }) {
  const [theme, setTheme] = useTheme();
  const toast = useToast();
  const logout = useMutation({
    mutationFn: () => session.logout(),
    onError: (error) => toast(`You are still signed in. ${errorText(error)}`, 'danger'),
  });
  return (
    <Menu
      align="end"
      trigger={<IconButton label="Account" icon={<CircleUser aria-hidden className="size-5" />} />}
    >
      {email && (
        <>
          <MenuLabel>
            <span className="block max-w-64 truncate">{email}</span>
          </MenuLabel>
          <MenuSeparator />
        </>
      )}
      <MenuChoices label="Theme" value={theme} choices={THEMES} onChange={setTheme} />
      <MenuSeparator />
      <MenuItem disabled={logout.isPending} onSelect={() => logout.mutate()}>
        <LogOut aria-hidden className="size-4" />
        Sign out
      </MenuItem>
    </Menu>
  );
}
