/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      // Every color is a reference to a CSS variable so the PAPER theme can
      // override the whole palette by swapping the `:root` triplets. Variables
      // hold space-separated RGB channels; Tailwind fills `<alpha-value>`.
      colors: {
        void: 'rgb(var(--c-void) / <alpha-value>)', // app background
        panel: 'rgb(var(--c-panel) / <alpha-value>)', // cards / panels
        panel2: 'rgb(var(--c-panel2) / <alpha-value>)', // raised chrome (top/status bars)
        edge: 'rgb(var(--c-edge) / <alpha-value>)', // 1px borders
        fg: 'rgb(var(--c-fg) / <alpha-value>)', // primary text
        dim: 'rgb(var(--c-dim) / <alpha-value>)', // muted / labels
        pos: 'rgb(var(--c-pos) / <alpha-value>)', // positive / green
        neg: 'rgb(var(--c-neg) / <alpha-value>)', // negative / red
        live: 'rgb(var(--c-live) / <alpha-value>)', // streaming / teal-cyan
        accent: 'rgb(var(--c-accent) / <alpha-value>)', // primary / highlights
        warn: 'rgb(var(--c-warn) / <alpha-value>)', // caution / amber
        allocation: 'rgb(var(--c-allocation) / <alpha-value>)', // allocation charts
      },
      fontFamily: {
        mono: ['"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
        sans: ['Inter', 'ui-sans-serif', 'system-ui', 'sans-serif'],
      },
    },
  },
  plugins: [],
}