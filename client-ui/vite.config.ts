import { readFileSync } from "node:fs";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig(({ mode }) => {
  if (mode === "admin-access") {
    return {
      plugins: [react()],
      define: { "process.env.NODE_ENV": JSON.stringify("production") },
      publicDir: false,
      build: {
        outDir: "../aist/static/aist/js", emptyOutDir: false,
        lib: { entry: "src/admin/access/index.tsx", formats: ["iife"], name: "AistUserAccess", fileName: () => "user-access.js" },
        rollupOptions: { output: {
          assetFileNames: "user-access.[ext]",
          banner: "/*! Generated from client-ui/src/admin/access; do not edit.\n" +
            readFileSync("node_modules/react/LICENSE", "utf8") + "\n" +
            readFileSync("node_modules/antd/LICENSE", "utf8") + " */",
        } },
      },
    };
  }
  if (mode === "admin-queue") {
    return {
      plugins: [react()],
      define: { "process.env.NODE_ENV": JSON.stringify("production") },
      publicDir: false,
      build: {
        outDir: "../aist/static/aist/js", emptyOutDir: false,
        lib: { entry: "src/admin/queue/index.jsx", formats: ["iife"], name: "AistDastQueue", fileName: () => "dast-queue.js" },
        rollupOptions: { output: {
          assetFileNames: "dast-queue.[ext]",
          banner: "/*! Generated from client-ui/src/admin/queue; do not edit.\n" +
            readFileSync("node_modules/react/LICENSE", "utf8") + "\n" +
            readFileSync("node_modules/antd/LICENSE", "utf8") + "\n" +
            readFileSync("node_modules/echarts/LICENSE", "utf8") + " */",
        } },
      },
    };
  }
  if (mode === "admin-dast") {
    return {
      plugins: [react()],
      define: { "process.env.NODE_ENV": JSON.stringify("production") },
      publicDir: false,
      build: {
        outDir: "../aist/static/aist/js",
        emptyOutDir: false,
        lib: { entry: "src/admin/dast/index.tsx", formats: ["iife"], name: "AistDast", fileName: () => "dast-admin.js" },
        rollupOptions: { output: {
          assetFileNames: "dast-admin.[ext]",
          banner: "/*! Generated from client-ui/src/admin/dast by npm run build; do not edit.\n" +
            readFileSync("node_modules/deep-chat/LICENSE", "utf8") + "\n" +
            readFileSync("node_modules/react/LICENSE", "utf8") + "\n" +
            readFileSync("node_modules/antd/LICENSE", "utf8") + "\n" +
            readFileSync("node_modules/@rjsf/core/LICENSE.md", "utf8") + "\n" +
            readFileSync("node_modules/fast-json-patch/LICENSE.txt", "utf8") + " */",
        } },
      },
    };
  }
  if (mode === "csrf-runtime") {
    return {
      publicDir: false,
      build: {
        outDir: "../aist/static/aist/js",
        emptyOutDir: false,
        minify: false,
        lib: {
          entry: "src/lib/csrf-runtime.js",
          formats: ["iife"],
          name: "AistCsrf",
          fileName: () => "csrf.js",
        },
        rollupOptions: {
          output: {
            banner: "/*! Generated from client-ui/src/lib/csrf-runtime.js by npm run build; do not edit.\n" +
              readFileSync("node_modules/js-cookie/LICENSE", "utf8") + " */",
          },
        },
      },
    };
  }
  return {
    plugins: [react()],
    build: {
      outDir: "dist",
      emptyOutDir: true,
      manifest: "assets/manifest.json",
      // A production build publishes no source maps; any other mode keeps them for debugging.
      sourcemap: mode !== "production",
      minify: false,
      rollupOptions: {
        input: { portal: "index.html", public: "src/public.ts" },
        output: {
          entryFileNames: "assets/[name]-[hash].js",
          chunkFileNames: "assets/chunk-[name]-[hash].js",
          assetFileNames: "assets/[name]-[hash][extname]",
        },
      },
    },
  };
});
