/**
 * Bundled and persisted uploaded fonts for the sandboxed SVG preview iframe.
 *
 * The server measures and renders svg slides with the bundled Noto Sans KR
 * and Pretendard faces (`servers/fastapi/services/svg_default_fonts.py`,
 * `svg_trusted_fonts.py`). The preview iframe has an opaque origin and a
 * strict CSP, so without an explicit `@font-face` the viewer's OS font would
 * be used and Korean text widths would differ from the measured layout.
 *
 * Only the families an SVG actually names get a face, and the iframe CSP
 * `font-src` lists exactly those font files (absolute URLs: `'self'` does not
 * match an opaque origin). The files are served with CORS by next.config.mjs
 * because a sandboxed document fetches fonts cross-origin. Uploaded fonts use
 * the existing font metadata API and are embedded after a parent-origin fetch.
 */
import {
  BUNDLED_FONT_PUBLIC_PREFIX,
  bundledFontFamily,
  normalizeBundledFamilyName,
} from "./authored-hybrid/bundled-fonts-manifest.ts";

export interface SvgPreviewFontFace {
  readonly family: string;
  /** Path below the public font prefix, or the parent-fetched uploaded asset URL. */
  readonly path: string;
  readonly format: "woff2" | "woff" | "truetype" | "opentype";
  /** CSS `font-weight` descriptor (a range for variable faces). */
  readonly weight: string;
  readonly style?: "normal" | "italic" | "oblique";
  /** Uploaded faces are fetched by the parent because the iframe has an opaque origin. */
  readonly dataUrl?: string;
}

/** Noto Sans KR ships as one variable TrueType file (no woff2 is bundled). */
const NOTO_SANS_KR_FACES: readonly SvgPreviewFontFace[] = Object.freeze([
  {
    family: "Noto Sans KR",
    path: "noto-sans-kr/NotoSansKR-Variable.ttf",
    format: "truetype",
    weight: "100 900",
  },
]);

function pretendardFaces(): readonly SvgPreviewFontFace[] {
  const entry = bundledFontFamily("Pretendard");
  if (!entry) return [];
  return entry.faces.map((face) => ({
    family: entry.family,
    path: `${entry.directory}/${face.browserFileName}`,
    format: "woff2" as const,
    weight: String(face.weight),
  }));
}

const FACES_BY_FAMILY: ReadonlyMap<string, readonly SvgPreviewFontFace[]> = new Map([
  [normalizeBundledFamilyName("Pretendard"), pretendardFaces()],
  [normalizeBundledFamilyName("Noto Sans KR"), NOTO_SANS_KR_FACES],
]);

function familiesUsedBySvg(svg: string): Set<string> {
  const used = new Set<string>();
  // Attribute values are quoted: font-family="Pretendard, 'Noto Sans KR'".
  const sources = [
    ...svg.matchAll(/font-family\s*=\s*"([^"]*)"/giu),
    ...svg.matchAll(/font-family\s*=\s*'([^']*)'/giu),
    ...svg.matchAll(/font-family\s*:\s*([^;"}>]*)/giu),
  ].map((match) => match[1]);
  for (const stack of sources) {
    for (const candidate of stack.replace(/&quot;|&apos;|&#x27;|&#39;/giu, "").split(",")) {
      const key = normalizeBundledFamilyName(candidate);
      if (key) used.add(key);
    }
  }
  return used;
}

/** Bundled families the SVG source names in `font-family` attributes/styles. */
export function bundledFamiliesUsedBySvg(svg: string): string[] {
  const used = familiesUsedBySvg(svg);
  return [...FACES_BY_FAMILY.keys()].filter((key) => used.has(key));
}

export function previewFontFacesForSvg(svg: string): SvgPreviewFontFace[] {
  return bundledFamiliesUsedBySvg(svg).flatMap((key) => [...(FACES_BY_FAMILY.get(key) ?? [])]);
}

export function previewFontUrl(origin: string, face: SvgPreviewFontFace): string {
  if (face.dataUrl) return face.dataUrl;
  return `${origin}${BUNDLED_FONT_PUBLIC_PREFIX}/${face.path}`;
}

function cssString(value: string): string {
  return value.replace(/[\\'"<>&\u0000-\u001f\u007f]/gu,
    (character) => `\\${character.codePointAt(0)!.toString(16)} `);
}

/** `@font-face` rules for exactly the given faces. */
export function previewFontFaceCss(origin: string, faces: readonly SvgPreviewFontFace[]): string {
  return faces
    .map(
      (face) =>
        `@font-face{font-family:'${cssString(face.family)}';font-style:${face.style ?? "normal"};font-weight:${face.weight};` +
        `font-display:block;src:url(${previewFontUrl(origin, face)}) format('${face.format}');}`,
    )
    .join("");
}

/** `font-src` directive value: the exact font files, or `'none'`. */
export function previewFontSrc(origin: string, faces: readonly SvgPreviewFontFace[]): string {
  if (faces.length === 0) return "'none'";
  return [...new Set(faces.map((face) => face.dataUrl ? "data:" : previewFontUrl(origin, face)))].join(" ");
}

interface UploadedFontMetadata { name: string; url: string; family_aliases?: unknown }
const MAX_FONT_BYTES = 12 * 1024 * 1024;
const uploadedFontBytes = new Map<string, Promise<string>>();
let uploadedFontMetadata: { origin: string; expires: number; request: Promise<UploadedFontMetadata[]> } | null = null;
let fontCacheEpoch = 0;
const templateFontRequests = new Map<string, Promise<SvgPreviewFontFace[]>>();
const fontInvalidationEvents = new Set<string>();

/** Resolve API asset paths onto this app's proxy, never fetch the advertised remote origin. */
export function uploadedPreviewFontAsset(url: string, origin: string): { url: string; format: SvgPreviewFontFace["format"] } | null {
  try {
    const parsed = new URL(url, origin);
    if (!/^https?:$/u.test(parsed.protocol) || parsed.search || parsed.hash) return null;
    if (!/^\/app_data\/fonts\/[^/]+$/u.test(parsed.pathname)) return null;
    const filename = decodeURIComponent(parsed.pathname.slice("/app_data/fonts/".length));
    if (/[\/\\\u0000-\u001f\u007f]/u.test(filename)) return null;
    const extension = /\.(ttf|otf|woff2?)$/iu.exec(filename)?.[1]?.toLowerCase();
    const format = extension === "ttf" ? "truetype" : extension === "otf" ? "opentype" : extension;
    if (format !== "truetype" && format !== "opentype" && format !== "woff" && format !== "woff2") return null;
    return { url: new URL(parsed.pathname, new URL(origin).origin).href, format };
  } catch { return null; }
}

export function clearSvgPreviewFontCache(): void {
  fontCacheEpoch += 1;
  uploadedFontMetadata = null;
  uploadedFontBytes.clear();
  templateFontRequests.clear();
}

/** Accept the presentation's existing immutable template pin, without asset paths. */
export function svgPreviewTemplatePin(theme: unknown): string | null {
  if (!theme || typeof theme !== "object") return null;
  const value = theme as Record<string, any>;
  const pin = value.svgTemplatePin ?? value.svg?.svgTemplatePin
    ?? value.svg?.styleSnapshot?.svg_template?.template_pin;
  if (!pin || typeof pin !== "object" || typeof pin.templateId !== "string"
    || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/iu.test(pin.templateId)
    || !Number.isSafeInteger(pin.revision) || pin.revision < 1
    || typeof pin.digest !== "string" || !/^sha256:[a-f0-9]{64}$/u.test(pin.digest)) return null;
  return JSON.stringify({ templateId: pin.templateId, revision: pin.revision, digest: pin.digest });
}

/** Owner-authorized server verification supplies actual bytes and intrinsic descriptors. */
export async function loadSvgPreviewTemplateFonts(svg: string, origin: string, pinKey: string): Promise<SvgPreviewFontFace[]> {
  const epoch = fontCacheEpoch;
  const key = JSON.stringify([origin, pinKey]);
  let request = templateFontRequests.get(key);
  if (!request) {
    const pin = JSON.parse(pinKey) as { templateId: string; revision: number; digest: string };
    if (svgPreviewTemplatePin({ svgTemplatePin: pin }) !== pinKey) return [];
    const url = new URL(`/api/v1/ppt/fonts/template/${encodeURIComponent(pin.templateId)}/versions/${pin.revision}`, origin);
    url.searchParams.set("digest", pin.digest);
    request = fetch(url, { credentials: "same-origin", cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000) })
      .then(async response => {
        if (!response.ok) throw new Error("svg_preview_template_fonts_unavailable");
        const body = await response.json();
        if (!Array.isArray(body.fonts)) throw new Error("svg_preview_template_fonts_invalid");
        const faces: SvgPreviewFontFace[] = [];
        const seen = new Set<string>();
        for (const font of body.fonts) {
          if (!font || typeof font.family !== "string" || !font.family.trim()
            || !Array.isArray(font.family_aliases) || !font.family_aliases.every((alias: unknown) => typeof alias === "string")
            || !Number.isInteger(font.weight) || font.weight < 100 || font.weight > 900 || font.style !== "normal"
            || !["truetype", "opentype", "woff", "woff2"].includes(font.format)
            || typeof font.data_url !== "string" || !/^data:font\/(?:ttf|otf|woff2?);base64,[A-Za-z0-9+/=]+$/u.test(font.data_url)) {
            throw new Error("svg_preview_template_fonts_invalid");
          }
          for (const family of [font.family, ...font.family_aliases] as string[]) {
            const identity = JSON.stringify([normalizeBundledFamilyName(family), font.weight, font.style]);
            if (seen.has(identity)) continue;
            seen.add(identity);
            faces.push({ family, weight: String(font.weight), style: font.style, format: font.format, path: "", dataUrl: font.data_url });
          }
        }
        return faces;
      });
    templateFontRequests.set(key, request);
    while (templateFontRequests.size > 8) templateFontRequests.delete(templateFontRequests.keys().next().value!);
    const pending = request;
    request.catch(() => { if (templateFontRequests.get(key) === pending) templateFontRequests.delete(key); });
  }
  try {
    const faces = await request;
    const used = familiesUsedBySvg(svg);
    return epoch === fontCacheEpoch ? faces.filter(face => used.has(normalizeBundledFamilyName(face.family))) : [];
  } catch { return []; }
}

/** Page-lifetime listeners keep module caches scoped even after every preview unmounts. */
export function registerSvgPreviewFontCacheInvalidation(events: readonly string[]): void {
  if (typeof window === "undefined") return;
  for (const event of events) {
    if (fontInvalidationEvents.has(event)) continue;
    fontInvalidationEvents.add(event);
    window.addEventListener(event, clearSvgPreviewFontCache);
  }
}

async function uploadedFonts(origin: string): Promise<UploadedFontMetadata[]> {
  if (uploadedFontMetadata?.origin === origin && uploadedFontMetadata.expires > Date.now()) {
    return uploadedFontMetadata.request;
  }
  const request = fetch(`${origin}/api/v1/ppt/fonts/uploaded`, {
    credentials: "same-origin", cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000),
  }).then(async (response) => {
    if (!response.ok) throw new Error("svg_preview_fonts_unavailable");
    const body = await response.json() as { fonts?: unknown };
    return Array.isArray(body.fonts) ? body.fonts.filter((font): font is UploadedFontMetadata =>
      font !== null && typeof font === "object" && typeof font.name === "string" && typeof font.url === "string") : [];
  });
  uploadedFontMetadata = { origin, expires: Date.now() + 30000, request };
  request.catch(() => { if (uploadedFontMetadata?.request === request) uploadedFontMetadata = null; });
  return request;
}

async function uploadedFontData(url: string): Promise<string> {
  const existing = uploadedFontBytes.get(url);
  if (existing) return existing;
  const request = fetch(url, {
    credentials: "same-origin", redirect: "error", signal: AbortSignal.timeout(10000),
  }).then(async (response) => {
    if (!response.ok || Number(response.headers.get("content-length")) > MAX_FONT_BYTES) {
      throw new Error("svg_preview_font_unavailable");
    }
    const bytes = new Uint8Array(await response.arrayBuffer());
    if (!bytes.length || bytes.length > MAX_FONT_BYTES) throw new Error("svg_preview_font_unavailable");
    const signature = Array.from(bytes.slice(0, 4), (value) => String.fromCharCode(value)).join("");
    if (!["\u0000\u0001\u0000\u0000", "OTTO", "wOFF", "wOF2", "true"].includes(signature)) {
      throw new Error("svg_preview_font_invalid");
    }
    let binary = "";
    for (let offset = 0; offset < bytes.length; offset += 32768) {
      binary += String.fromCharCode(...bytes.subarray(offset, offset + 32768));
    }
    const mime = signature === "OTTO" ? "otf" : signature === "wOFF" ? "woff" : signature === "wOF2" ? "woff2" : "ttf";
    return `data:font/${mime};base64,${btoa(binary)}`;
  });
  uploadedFontBytes.set(url, request);
  while (uploadedFontBytes.size > 8) uploadedFontBytes.delete(uploadedFontBytes.keys().next().value!);
  request.catch(() => { if (uploadedFontBytes.get(url) === request) uploadedFontBytes.delete(url); });
  return request;
}

/** Uses persisted family names; missing metadata or files keep the existing fallback. */
export async function loadSvgPreviewUploadedFonts(svg: string, origin: string): Promise<SvgPreviewFontFace[]> {
  const epoch = fontCacheEpoch;
  const used = familiesUsedBySvg(svg);
  for (const family of FACES_BY_FAMILY.keys()) used.delete(family);
  for (const family of ["serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "inherit"]) used.delete(family);
  if (!used.size) return [];
  try {
    // The compact API has no weight metadata. Use one face per family rather
    // than register several unknown weights under the same 400 descriptor.
    const fonts = new Map<string, { font: UploadedFontMetadata; family: string }>();
    const metadata = await uploadedFonts(origin);
    if (epoch !== fontCacheEpoch) return [];
    for (const font of metadata) {
      const aliases = Array.isArray(font.family_aliases)
        ? font.family_aliases.filter((name): name is string => typeof name === "string") : [];
      for (const name of [font.name, ...aliases]) {
        const family = normalizeBundledFamilyName(name);
        if (used.has(family) && !fonts.has(family)) fonts.set(family, { font, family: name });
      }
    }
    const faces = await Promise.all([...fonts.values()].slice(0, 8).map(async ({ font, family }): Promise<SvgPreviewFontFace | null> => {
      const asset = uploadedPreviewFontAsset(font.url, origin);
      if (!asset) return null;
      try {
        return { family, path: asset.url, format: asset.format, weight: "400", dataUrl: await uploadedFontData(asset.url) };
      } catch { return null; }
    }));
    return epoch === fontCacheEpoch ? faces.filter((face): face is SvgPreviewFontFace => face !== null) : [];
  } catch { return []; }
}

/**
 * `fontSrc` is `'none'`, `data:` (digest-verified fixed-glyph previews embed
 * their faces) or the exact bundled font file URLs the SVG names.
 */
export function buildSvgPreviewCsp(fontSrc: string): string {
  return [
    "default-src 'none'",
    "base-uri 'none'",
    "object-src 'none'",
    "connect-src 'none'",
    "img-src data:",
    `font-src ${fontSrc}`,
    "style-src 'unsafe-inline'",
    "script-src 'none'",
  ].join("; ");
}

/** The iframe document for a sanitized SVG; the iframe stays `sandbox=""`. */
export function buildSvgPreviewSrcDoc(svgSource: string, origin: string, fixedGlyph: boolean,
  uploadedFaces: readonly SvgPreviewFontFace[] = []): string {
  const withoutForeignDocument = svgSource
    .replace(/<script\b[\s\S]*?<\/script\s*>/gi, "")
    .replace(/<foreignObject\b[\s\S]*?<\/foreignObject\s*>/gi, "");
  // Fixed-glyph SVGs carry their own faces; every other SVG gets the bundled
  // families it names so widths match the server measurement.
  const used = familiesUsedBySvg(withoutForeignDocument);
  const faces = fixedGlyph ? [] : [...previewFontFacesForSvg(withoutForeignDocument), ...uploadedFaces.filter((face) =>
    used.has(normalizeBundledFamilyName(face.family)) && /^data:font\/(?:ttf|otf|woff2?);base64,[A-Za-z0-9+/=]+$/u.test(face.dataUrl ?? ""))];
  const csp = buildSvgPreviewCsp(fixedGlyph ? "data:" : previewFontSrc(origin, faces));
  const fontCss = previewFontFaceCss(origin, faces);
  return `<!doctype html><meta http-equiv="Content-Security-Policy" content="${csp}"><style>${fontCss}html,body{margin:0;width:100%;height:100%;overflow:hidden}body>svg{display:block;width:100%;height:100%}</style><body>${withoutForeignDocument}</body>`;
}
