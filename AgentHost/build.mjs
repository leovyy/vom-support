import { build } from "esbuild";

// 保留 Pi 的原生 ESM 包边界，避免打包展开循环依赖时改变初始化顺序。
await build({
  entryPoints: ["support-agent.mjs"],
  outfile: "dist/support-agent.mjs",
  bundle: true,
  packages: "external",
  platform: "node",
  target: "node22",
  format: "esm",
  legalComments: "external",
});
