/** The design system for review. Not part of the production build; everything here is a sample. */
import { ChevronsUpDown, CircleUser } from 'lucide-react';
import { Route, Routes } from 'react-router';

import { AppShell } from '../app/AppShell';
import { NotFoundPage } from '../app/NotFoundPage';
import { Button, IconButton } from '../components/Button';
import { Menu, MenuChoices, MenuItem, MenuLabel, MenuSeparator } from '../components/Menu';
import { useTheme } from '../lib/theme';
import { AnswerSample } from './AnswerSample';
import { ComponentSamples } from './ComponentSamples';
import { EmptySample } from './EmptySample';

const THEMES = [
  { value: 'system', label: 'Use system theme' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
] as const;

function WorkspaceMenu() {
  return (
    <Menu
      trigger={
        <Button variant="ghost" className="max-w-full">
          <span className="truncate">Sample workspace</span>
          <ChevronsUpDown aria-hidden className="size-4 shrink-0 text-text-2" />
        </Button>
      }
    >
      <MenuLabel>Workspaces</MenuLabel>
      <MenuItem>Sample workspace</MenuItem>
      <MenuItem>मानव संसाधन नीतियाँ</MenuItem>
      <MenuSeparator />
      <MenuItem>Create workspace</MenuItem>
    </Menu>
  );
}

function UserMenu() {
  const [theme, setTheme] = useTheme();
  return (
    <Menu
      align="end"
      trigger={<IconButton label="Account" icon={<CircleUser aria-hidden className="size-5" />} />}
    >
      <MenuLabel>sample@example.com</MenuLabel>
      <MenuSeparator />
      <MenuChoices label="Theme" value={theme} choices={THEMES} onChange={setTheme} />
      <MenuSeparator />
      <MenuItem>Sign out</MenuItem>
    </Menu>
  );
}

export function Component() {
  return (
    <Routes>
      <Route
        element={
          <AppShell
            base="/review"
            notice="Design review: everything on these pages is a sample."
            workspaceMenu={<WorkspaceMenu />}
            userMenu={<UserMenu />}
          />
        }
      >
        <Route index element={<ComponentSamples />} />
        <Route path="documents" element={<EmptySample />} />
        <Route path="ask" element={<AnswerSample />} />
        <Route path="settings" element={<EmptySample />} />
      </Route>
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  );
}
