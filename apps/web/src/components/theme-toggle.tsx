'use client';

import { Monitor, Moon, Sun } from 'lucide-react';
import { useTheme } from 'next-themes';
import { useSyncExternalStore } from 'react';

const noop = () => () => {};

export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  // Avoid a hydration mismatch: the theme is only known on the client.
  const mounted = useSyncExternalStore(noop, () => true, () => false);
  const options = [
    { value: 'light', icon: Sun, label: 'Light theme' },
    { value: 'dark', icon: Moon, label: 'Dark theme' },
    { value: 'system', icon: Monitor, label: 'System theme' },
  ] as const;
  return (
    <div className="flex rounded-lg border border-border p-0.5" role="radiogroup" aria-label="Theme">
      {options.map(({ value, icon: Icon, label }) => (
        <button
          key={value}
          role="radio"
          aria-checked={mounted && theme === value}
          aria-label={label}
          title={label}
          onClick={() => setTheme(value)}
          className={`flex-1 rounded-md p-1.5 transition-colors ${
            mounted && theme === value ? 'bg-surface-2 text-fg' : 'text-muted hover:text-fg'
          }`}
        >
          <Icon className="mx-auto size-3.5" />
        </button>
      ))}
    </div>
  );
}
