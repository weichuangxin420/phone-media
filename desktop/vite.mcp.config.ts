/** MCP 是唯一新增的主进程第三方运行时依赖：打成单个 CJS，安装包无需 node_modules。 */
import { builtinModules } from "node:module";
import { resolve } from "node:path";
import { defineConfig } from "vite";

export default defineConfig({
  build: {
    outDir: "dist-electron/electron", emptyOutDir: false,
    target: "node22", minify: false,
    license: { fileName: "mcp-licenses.txt" },
    lib: { entry: resolve(__dirname, "src/electron/mcp-server.ts"), formats: ["cjs"], fileName: () => "mcp-server.js" },
    rollupOptions: { external: [/^node:/u, ...builtinModules], output: { exports: "named" } },
  },
});
