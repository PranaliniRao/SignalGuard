import type { Config } from 'tailwindcss'

/* Every colour reads from CSS variables in src/styles/tokens.css. */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        // Palette
        forest: {
          deep: 'rgb(var(--forest-deep) / <alpha-value>)',
          surface: 'rgb(var(--forest-surface) / <alpha-value>)',
        },
        teal: { muted: 'rgb(var(--teal-muted) / <alpha-value>)' },
        lily: { DEFAULT: 'rgb(var(--lily-pink) / <alpha-value>)', hover: 'rgb(var(--lily-pink-hover) / <alpha-value>)' },
        sage: 'rgb(var(--sage) / <alpha-value>)',
        turquoise: 'rgb(var(--turquoise) / <alpha-value>)',
        ivory: 'rgb(var(--ivory) / <alpha-value>)',
        // Semantic roles
        canvas: 'rgb(var(--canvas) / <alpha-value>)',
        surface: 'rgb(var(--surface) / <alpha-value>)',
        elevated: 'rgb(var(--elevated) / <alpha-value>)',
        ink: 'rgb(var(--ink) / <alpha-value>)',
        // Secondary / muted text are true ivory alphas so they blend with whatever sits underneath.
        muted: 'rgb(var(--ivory) / calc(var(--alpha-secondary) * <alpha-value>))',
        faint: 'rgb(var(--ivory) / calc(var(--alpha-muted) * <alpha-value>))',
        accent: { DEFAULT: 'rgb(var(--accent) / <alpha-value>)', soft: 'rgb(var(--accent-soft) / <alpha-value>)' },
        highlight: 'rgb(var(--highlight) / <alpha-value>)',
        success: 'rgb(var(--success) / <alpha-value>)',
        warning: 'rgb(var(--warning) / <alpha-value>)',
        danger: 'rgb(var(--danger) / <alpha-value>)',
        // Legacy aliases (resolve to accent / sage — see tokens.css)
        cyan: 'rgb(var(--cyan) / <alpha-value>)',
        violet: 'rgb(var(--violet) / <alpha-value>)',
      },
      borderColor: {
        subtle: 'rgb(var(--ivory) / calc(var(--border-ivory-alpha) * <alpha-value>))',
        'sage-subtle': 'rgb(var(--sage) / calc(var(--border-sage-alpha) * <alpha-value>))',
      },
      borderRadius: { panel: 'var(--radius-panel)', feature: 'var(--radius-feature)', control: 'var(--radius-control)' },
      boxShadow: { panel: 'var(--shadow-panel)', feature: 'var(--shadow-feature)', glow: 'var(--shadow-glow)' },
      fontFamily: {
        sans: ['Times New Roman', 'Times', 'serif'],
        mono: ['Times New Roman', 'Times', 'serif'],
        display: ['Times New Roman', 'Times', 'serif'],
      },
      letterSpacing: { display: '-0.045em', editorial: '-0.022em' },
      transitionDuration: { fast: 'var(--duration-fast)', base: 'var(--duration-base)', slow: 'var(--duration-slow)' },
      transitionTimingFunction: { soft: 'var(--ease-out)' },
    },
  },
  plugins: [],
} satisfies Config
