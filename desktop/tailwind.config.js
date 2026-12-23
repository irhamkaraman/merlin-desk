/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        snowbg: "#08101A",
        snowside: "#0B1522",
        snowcard: "#0F1A28",
        ice1: "#38BDF8",
        ice2: "#7DD3FC",
        ice3: "#BAE6FD",
        coral: "#FF6B78",
      },
      fontFamily: {
        sans: ['"Segoe UI Variable Text"', '"Segoe UI Variable Display"', '"Segoe UI"', "system-ui", "sans-serif"],
      },
    },
  },
  plugins: [],
};
