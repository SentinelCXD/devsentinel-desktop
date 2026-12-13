import { useState } from 'react';

export default function ThemeToggle() {
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme === 'light' ? 'light' : 'dark');
  const nextTheme = theme === 'dark' ? 'light' : 'dark';
  const currentLabel = theme === 'dark' ? '深色' : '浅色';
  const switchLabel = nextTheme === 'light' ? '切换到浅色主题' : '切换到深色主题';

  return (
    <button
      type="button"
      aria-label={`${currentLabel}主题，${switchLabel}`}
      title={switchLabel}
      onClick={() => {
        document.documentElement.dataset.theme = nextTheme;
        setTheme(nextTheme);
        try {
          localStorage.setItem('devsentinel-theme', nextTheme);
        } catch {
          // Continue using the selected theme for this window.
        }
      }}
      className="inline-flex h-9 min-w-14 shrink-0 items-center justify-center rounded-lg border border-line-strong px-3 text-xs leading-5 font-medium text-secondary hover:bg-interactive focus-visible:outline-2 focus-visible:outline-accent-line"
    >
      {currentLabel}
    </button>
  );
}
