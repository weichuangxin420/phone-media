/**
 * 预加载脚本打包配置。
 *
 * 三个渲染窗口都启用 sandbox，沙箱化的 preload 只能加载单个文件、不能 require
 * 相对路径（../shared/contract）。因此用 Vite/rollup 把 preload 与它引用的
 * 共享常量打成一个自包含的 CJS 文件，electron 保持外部依赖。
 */
import { resolve } from "node:path";
import { defineConfig } from "vite";

export default defineConfig({
  build: {
    outDir: "dist-electron/electron",
    emptyOutDir: false,
    minify: false,
    target: "node22",
    lib: {
      entry: resolve(__dirname, "src/electron/preload.ts"),
      formats: ["cjs"],
      fileName: () => "preload.js",
    },
    rollupOptions: {
      external: ["electron"],
      output: { exports: "auto" },
    },
  },
});
