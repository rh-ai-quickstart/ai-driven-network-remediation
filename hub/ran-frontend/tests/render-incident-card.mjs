import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { transformWithEsbuild } from "vite";

async function loadComponent(name) {
  const filename = `${name}.jsx`;
  const source = readFileSync(new URL(`../src/components/${filename}`, import.meta.url), "utf8");
  const { code } = await transformWithEsbuild(source, filename, { loader: "jsx", format: "cjs", jsx: "automatic" });
  const module = { exports: {} };
  new Function("require", "module", "exports", code)(createRequire(import.meta.url), module, module.exports);
  return module.exports[name];
}

const AnomalyTable = await loadComponent("AnomalyTable");

export function renderIncidentCard(anomaly) {
  return renderToStaticMarkup(createElement(AnomalyTable, { anomalies: [anomaly] }));
}

export async function renderCellBandGrid(anomaly) {
  const CellBandGrid = await loadComponent("CellBandGrid");
  return renderToStaticMarkup(createElement(CellBandGrid, { anomalies: [anomaly] }));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  process.stdout.write(renderIncidentCard(JSON.parse(input)));
}
