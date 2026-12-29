import { readFileSync } from "node:fs";

import react from "@vitejs/plugin-react";
import { defineConfig, type UserConfig } from "vite";

/** One admin page's script and styles, built from its directory under src/admin into AIST's static files. */
function adminBundle({ directory, entry, name, file, licences }: {
  directory: string; entry: string; name: string; file: string; licences: string[];
}): UserConfig {
  return {
    plugins: [react()],
    define: { "process.env.NODE_ENV": JSON.stringify("production") },
    publicDir: false,
    build: {
      outDir: "../aist/static/aist/js",
      emptyOutDir: false,
      lib: { entry: `src/admin/${directory}/${entry}`, formats: ["iife"], name, fileName: () => `${file}.js` },
      rollupOptions: { output: {
        assetFileNames: `${file}.[ext]`,
        banner: `/*! Generated from client-ui/src/admin/${directory}; do not edit.\n` +
          licences.map((path) => readFileSync(`node_modules/${path}`, "utf8")).join("\n") + " */",
      } },
    },
  };
}

const ADMIN_BUNDLES: Record<string, UserConfig> = {
  "admin-access": adminBundle({
    directory: "access", entry: "index.tsx", name: "AistUserAccess", file: "user-access",
    licences: ["react/LICENSE", "antd/LICENSE"],
  }),
  "admin-queue": adminBundle({
    directory: "queue", entry: "index.jsx", name: "AistDastQueue", file: "dast-queue",
    licences: ["react/LICENSE", "antd/LICENSE", "echarts/LICENSE"],
  }),
  "admin-select": adminBundle({
    directory: "select", entry: "index.tsx", name: "AistSelect", file: "select-field",
    licences: ["react/LICENSE", "antd/LICENSE"],
  }),
  "admin-retest": adminBundle({
    directory: "retest", entry: "index.tsx", name: "AistRetest", file: "retest",
    licences: ["react/LICENSE", "antd/LICENSE"],
  }),
  "admin-dast": adminBundle({
    directory: "dast", entry: "index.tsx", name: "AistDast", file: "dast-admin",
    licences: ["@ant-design/x/LICENSE", "react/LICENSE", "antd/LICENSE", "@rjsf/core/LICENSE.md", "fast-json-patch/LICENSE.txt"],
  }),
};

export default defineConfig(({ mode }) => {
  if (ADMIN_BUNDLES[mode]) return ADMIN_BUNDLES[mode];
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
