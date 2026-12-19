/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx,ts,tsx}'],
  theme: {
    extend: {
      colors: {
        steal: '#16a34a',
        good: '#0891b2',
        fair: '#d97706',
        expensive: '#dc2626',
      },
    },
  },
  plugins: [],
}
