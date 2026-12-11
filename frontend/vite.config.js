import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In dev, run `python -m marathon_coach.web` and Vite proxies /api to it.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://127.0.0.1:8501" } },
});
