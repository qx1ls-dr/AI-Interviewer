import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // FastAPI сверяет Origin браузера с Host. Строковый вариант прокси Vite меняет Host.
    proxy: {
      "/api": {
        target: process.env.API_TARGET || "http://127.0.0.1:8000",
        changeOrigin: false,
      },
    },
  },
});
