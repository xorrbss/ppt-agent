import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  buildSvgPreviewSrcDoc,
  clearSvgPreviewFontCache,
  loadSvgPreviewTemplateFonts,
  svgPreviewTemplatePin,
  bundledFamiliesUsedBySvg,
  previewFontFacesForSvg,
} from "./svg-preview-fonts.ts";
import { svgPreviewPrefetchTarget } from "./svg-slide-revision.ts";

const ORIGIN = "https://deck.example.test";
const publicDir = path.join(import.meta.dirname, "..", "public", "fonts");

const svg = (family: string) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><text font-family="${family}">가</text></svg>`;

function cspOf(doc: string): Map<string, string> {
  const content = /http-equiv="Content-Security-Policy" content="([^"]*)"/u.exec(doc)?.[1] ?? "";
  return new Map(
    content.split("; ").map((directive) => {
      const [name, ...rest] = directive.split(" ");
      return [name, rest.join(" ")] as const;
    }),
  );
}

test("iframe document declares the bundled family and CSP allows only that font path", () => {
  const doc = buildSvgPreviewSrcDoc(svg("Pretendard, sans-serif"), ORIGIN, false);
  assert.match(doc, /@font-face\{font-family:'Pretendard'/u);
  const csp = cspOf(doc);
  assert.deepEqual((csp.get("font-src") ?? "").split(" ").sort(), [
    `${ORIGIN}/fonts/pretendard/Pretendard-Bold.woff2`,
    `${ORIGIN}/fonts/pretendard/Pretendard-Regular.woff2`,
  ]);
  assert.doesNotMatch(doc, /Noto Sans KR/u);
  for (const directive of ["default-src", "connect-src", "script-src", "base-uri", "object-src"]) {
    assert.equal(csp.get(directive), "'none'", directive);
  }
});

test("Noto Sans KR is served from its bundled variable file", () => {
  const doc = buildSvgPreviewSrcDoc(svg("'Noto Sans KR'"), ORIGIN, false);
  assert.match(doc, /font-family:'Noto Sans KR'[^}]*font-weight:100 900/u);
  assert.equal(cspOf(doc).get("font-src"), `${ORIGIN}/fonts/noto-sans-kr/NotoSansKR-Variable.ttf`);
});

test("every face the preview can reference exists under public/fonts", () => {
  const faces = previewFontFacesForSvg(svg("Pretendard, Noto Sans KR"));
  assert.equal(faces.length, 3);
  for (const face of faces) {
    assert.ok(existsSync(path.join(publicDir, face.path)), face.path);
  }
});

test("svg naming no bundled family keeps font-src none and no @font-face", () => {
  const doc = buildSvgPreviewSrcDoc(svg("Arial"), ORIGIN, false);
  assert.equal(cspOf(doc).get("font-src"), "'none'");
  assert.doesNotMatch(doc, /@font-face/u);
  assert.deepEqual(bundledFamiliesUsedBySvg(svg("Arial")), []);
});

test("fixed-glyph previews keep data: fonts and add no network font", () => {
  const doc = buildSvgPreviewSrcDoc(svg("Pretendard"), ORIGIN, true);
  assert.equal(cspOf(doc).get("font-src"), "data:");
  assert.doesNotMatch(doc, /@font-face/u);
});

test("style-declared families are found and scripts are stripped", () => {
  const doc = buildSvgPreviewSrcDoc(
    `<svg><script>x()</script><text style="fill:red;font-family:'Pretendard'">a</text></svg>`,
    ORIGIN,
    false,
  );
  assert.match(doc, /@font-face/u);
  assert.doesNotMatch(doc, /<script/u);
});

test("presenter prefetch targets only slides that need materialization", () => {
  assert.equal(svgPreviewPrefetchTarget(null), null);
  assert.equal(svgPreviewPrefetchTarget({ id: "a", svg_content: "<svg/>" }), null);
  assert.deepEqual(svgPreviewPrefetchTarget({ id: "a", svg_content: '<svg id="source-slot-1"/>' }), {
    slideId: "a",
    revision: '<svg id="source-slot-1"/>',
  });
  assert.deepEqual(
    svgPreviewPrefetchTarget({ id: "a", content: { svgAssetManifest: { slideRevision: "r1" } } }),
    { slideId: "a", revision: "r1" },
  );
  assert.equal(
    svgPreviewPrefetchTarget({ id: "a", content: { svgReceipt: { fixedGlyphPreview: {} } } }),
    null,
  );
});


test("template pin uses the actual presentation snapshot and rejects paths or stale shapes", () => {
  const pin = { templateId: "598a8650-03c2-4d0c-97c6-5ead22dad9c1", revision: 1, digest: "sha256:" + "a".repeat(64) };
  assert.equal(svgPreviewTemplatePin({ svg: { styleSnapshot: { svg_template: { template_pin: pin } } } }), JSON.stringify(pin));
  assert.equal(svgPreviewTemplatePin({ svgTemplatePin: { ...pin, templateId: "../other" } }), null);
  assert.equal(svgPreviewTemplatePin({ svgTemplatePin: { ...pin, revision: 0 } }), null);
  assert.equal(svgPreviewTemplatePin({ svgTemplatePin: { ...pin, digest: "bad" } }), null);
});

test("template faces register each intrinsic weight and named alias using authenticated same-origin data", async () => {
  const originalFetch = globalThis.fetch;
  clearSvgPreviewFontCache();
  const pin = { templateId: "598a8650-03c2-4d0c-97c6-5ead22dad9c1", revision: 1, digest: "sha256:" + "a".repeat(64) };
  const key = svgPreviewTemplatePin({ svgTemplatePin: pin })!;
  let calls = 0;
  globalThis.fetch = (async (input, init) => {
    calls++;
    const url = new URL(String(input));
    assert.equal(url.origin, ORIGIN);
    assert.equal(url.pathname, `/api/v1/ppt/fonts/template/${pin.templateId}/versions/1`);
    assert.equal(url.searchParams.get("digest"), pin.digest);
    assert.equal(init?.credentials, "same-origin");
    assert.equal(init?.cache, "no-store");
    assert.equal(init?.redirect, "error");
    return new Response(JSON.stringify({ fonts: [400, 500, 700, 800].map((weight, index) => ({
      family: "Paperlogy", family_aliases: ["Paperlogy", `Paperlogy ${weight}`], weight, style: "normal",
      format: "truetype", digest: "sha256:" + String(index).repeat(64), data_url: `data:font/ttf;base64,AAEAAA${index}=`,
    })) }));
  }) as typeof fetch;
  try {
    const source = svg("Paperlogy, Paperlogy 700");
    const faces = await loadSvgPreviewTemplateFonts(source, ORIGIN, key);
    assert.deepEqual(faces.filter(face => face.family === "Paperlogy").map(face => face.weight), ["400", "500", "700", "800"]);
    assert.equal(faces.filter(face => face.family === "Paperlogy 700").length, 1);
    const doc = buildSvgPreviewSrcDoc(source, ORIGIN, false, faces);
    for (const weight of [400, 500, 700, 800]) assert.ok(doc.includes(`font-family:'Paperlogy';font-style:normal;font-weight:${weight};`));
    assert.equal(cspOf(doc).get("font-src"), "data:");
    assert.equal(cspOf(doc).get("connect-src"), "'none'");
    const fixed = buildSvgPreviewSrcDoc(source, ORIGIN, true, faces);
    assert.doesNotMatch(fixed, /@font-face/u);
    await loadSvgPreviewTemplateFonts(source, ORIGIN, key);
    assert.equal(calls, 1);
    clearSvgPreviewFontCache();
    await loadSvgPreviewTemplateFonts(source, ORIGIN, key);
    assert.equal(calls, 2);
    clearSvgPreviewFontCache();
    globalThis.fetch = (async () => new Response("", { status: 404 })) as typeof fetch;
    assert.deepEqual(await loadSvgPreviewTemplateFonts(source, ORIGIN, key), []);
  } finally {
    globalThis.fetch = originalFetch;
    clearSvgPreviewFontCache();
  }
});
