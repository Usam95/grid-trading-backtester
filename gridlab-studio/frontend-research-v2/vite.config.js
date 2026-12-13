import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
export default defineConfig({
    plugins: [react()],
    base: "/research-v2/",
    build: {
        outDir: "../frontend-research-v2-dist",
        emptyOutDir: true,
    },
    server: {
        port: 5174,
        proxy: {
            "/api": "http://127.0.0.1:8000",
        },
    },
    test: {
        environment: "jsdom",
        setupFiles: "./src/test/setup.ts",
        exclude: ["tests/browser/**", "tests/integration/**", "node_modules/**"],
    },
});
