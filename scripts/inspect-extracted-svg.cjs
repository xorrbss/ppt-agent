#!/usr/bin/env node
'use strict';

// node scripts/inspect-extracted-svg.cjs input.json [report.json]
// Counts are per text element, except collisions (pairs). Bounds are in root
// viewBox units. Variants can supply their own row.viewBounds[view][slotId]. Positional boxes
// cannot reliably identify layers after extraction or a layout change.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');

function executable() {
  const roots = [process.env.ProgramFiles, process.env['ProgramFiles(x86)'], process.env.LOCALAPPDATA];
  const choices = [
    process.env.CHROME_PATH, process.env.PUPPETEER_EXECUTABLE_PATH,
    ...roots.filter(Boolean).flatMap(dir => [
      path.join(dir, 'Google/Chrome/Application/chrome.exe'),
      path.join(dir, 'Microsoft/Edge/Application/msedge.exe'),
    ]),
    '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/microsoft-edge',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ];
  const file = choices.find(p => p && path.isAbsolute(p) && fs.existsSync(p));
  if (!file) throw Error('Set CHROME_PATH to a Chrome or Edge executable.');
  return file;
}

// Chrome's remote-debugging-pipe uses NUL-delimited JSON on inherited
// descriptors 3 and 4. There is never a listening port or a WebSocket.
function connect(child) {
  const [, , , input, output] = child.stdio;
  let seq = 0, pending = '', closed = false;
  const calls = new Map();
  function stop() {
    closed = true;
    for (const call of calls.values()) call.reject(Error('Browser disconnected.'));
    calls.clear();
  }
  child.once('error', stop);
  child.once('exit', stop);
  input.on('error', stop);
  output.on('error', stop);
  output.setEncoding('utf8').on('data', chunk => {
    const messages = (pending + chunk).split('\0');
    pending = messages.pop();
    for (const message of messages) {
      const { id, error, result } = JSON.parse(message);
      const call = calls.get(id);
      if (!call) continue;
      calls.delete(id);
      if (error) call.reject(Error('Browser command failed: ' + call.method));
      else call.resolve(result);
    }
  });
  return async (method, params = {}, sessionId) => {
    if (closed) throw Error('Browser disconnected.');
    const id = ++seq;
    let timer;
    try {
      return await new Promise((resolve, reject) => {
        calls.set(id, { method, resolve, reject });
        timer = setTimeout(() => reject(Error('Browser timeout: ' + method)), 30000);
        input.write(JSON.stringify({ id, method, params, sessionId }) + '\0');
      });
    } finally {
      clearTimeout(timer);
      calls.delete(id);
    }
  };
}

// This function runs in the blank page. Its arguments are CDP values, never
// interpolated into executable code. Only rebuild the extractor's vocabulary.
async function inspect(xml, width, height, bounds, cells) {
  const ns = 'http://www.w3.org/2000/svg';
  const tags = new Set(('svg g text tspan rect line ellipse circle polygon polyline path image title desc ' +
    'defs use pattern clipPath linearGradient radialGradient stop').split(' '));
  const attrs = new Set((
    'id x y dx dy x1 y1 x2 y2 cx cy r rx ry width height viewBox preserveAspectRatio transform ' +
    'overflow opacity fill fill-opacity stroke stroke-width stroke-opacity stroke-dasharray points d ' +
    'font-family font-size font-weight font-style text-anchor dominant-baseline letter-spacing ' +
    'textLength lengthAdjust visibility display direction writing-mode rotate text-rendering ' +
    'stop-color stop-opacity offset patternUnits clipPathUnits clip-path'
  ).split(' '));
  const safeId = /^[A-Za-z0-9_.:-]{1,128}$/;
  const ids = new Set();
  const references = [];
  function rebuild(node) {
    if (!tags.has(node.localName) || (node.namespaceURI && node.namespaceURI !== ns)) throw Error();
    const el = document.createElementNS(ns, node.localName);
    for (const a of node.attributes) {
      const key = a.localName, value = a.value;
      if (/^on/i.test(key)) throw Error();
      if (a.namespaceURI === 'http://www.w3.org/2000/xmlns/') continue;
      if (a.name === 'xml:space') {
        el.setAttributeNS(a.namespaceURI, a.name, value);
        continue;
      }
      if (key === 'href' && node.localName === 'image' &&
          /^data:image\/(png|jpeg);base64,[a-z0-9+/]+=*$/i.test(value)) continue;
      if (key === 'href' && node.localName === 'use' && !a.namespaceURI) {
        if (!value.startsWith('#') || !safeId.test(value.slice(1)) || node.closest('defs')) throw Error();
        references.push([value.slice(1), ['circle', 'path', 'polygon', 'rect', 'g']]);
        el.setAttribute(key, value);
        continue;
      }
      if (a.namespaceURI || (!attrs.has(key) && !key.startsWith('data-'))) throw Error();
      if (key.startsWith('data-')) {
        if (key === 'data-row' || key === 'data-col') el.setAttribute(key, '');
        continue;
      }
      if (key === 'id') {
        if (!safeId.test(value) || ids.has(value)) throw Error();
        ids.add(value);
      }
      if (['fill', 'stroke', 'stop-color', 'clip-path'].includes(key)) {
        const local = /^url\(#([\w.:-]+)\)$/.exec(value);
        if (local && ['fill', 'stroke'].includes(key) && node.closest('defs')) {
          references.push([local[1], ['linearGradient', 'radialGradient']]);
        } else if (local && key !== 'stop-color' && !node.closest('defs')) {
          references.push([local[1], key === 'clip-path' ? ['clipPath'] : ['linearGradient', 'radialGradient', 'pattern']]);
        } else if (key === 'clip-path' ||
                   !/^(?:#[a-f0-9]{3,8}|[a-z]+|rgba?\([\d.,%\s]+\))$/i.test(value)) throw Error();
      }
      el.setAttribute(key, value);
    }
    for (const child of node.childNodes) {
      if (child.nodeType === Node.ELEMENT_NODE) el.append(rebuild(child));
      else if (child.nodeType === Node.TEXT_NODE || child.nodeType === Node.CDATA_SECTION_NODE) {
        // Materialized multi-line slots have a bare first line, then tspans.
        if (node.localName === 'text' && node.childElementCount && child.data.trim()) {
          const span = document.createElementNS(ns, 'tspan');
          span.textContent = child.data;
          el.append(span);
        } else el.append(child.data);
      }
    }
    return el;
  }
  let root;
  try {
    if (/<!DOCTYPE|<!ENTITY|<\?(?!xml\s)/i.test(xml)) throw Error();
    const doc = new DOMParser().parseFromString(xml, 'application/xml');
    if (doc.querySelector('parsererror') || doc.documentElement.localName !== 'svg') throw Error();
    root = rebuild(doc.documentElement);
    for (const [id, allowed] of references) {
      const target = root.getElementById(id);
      if (!target?.closest('defs') || !allowed.includes(target.localName)) throw Error();
    }
  } catch {
    return { error: 'invalid_or_unsupported_svg' };
  }
  root.setAttribute('width', width);
  root.setAttribute('height', height);
  document.body.replaceChildren(root);
  root.getBoundingClientRect(); // trigger layout and font selection
  await document.fonts.ready;

  function viewport(svg) {
    const v = svg.viewBox.baseVal;
    const box = svg.hasAttribute('viewBox') ? [v.x, v.y, v.width, v.height]
      : [0, 0, svg.width.baseVal.value, svg.height.baseVal.value];
    if (!(box[2] > 0 && box[3] > 0)) throw Error();
    return { box, inverse: svg.getScreenCTM().inverse() };
  }
  const canvas = viewport(root);
  function corners(el) {
    const { x, y, width: w, height: h } = el.getBBox();
    const matrix = el.getScreenCTM();
    if (!matrix || !w || !h) return [];
    return [[x,y], [x+w,y], [x+w,y+h], [x,y+h]].map(([x,y]) =>
      new DOMPoint(x, y).matrixTransform(matrix));
  }
  function project(points, inverse) {
    return points.map(p => {
      const q = p.matrixTransform(inverse);
      if (!Number.isFinite(q.x) || !Number.isFinite(q.y)) throw Error();
      return q;
    });
  }
  const tolerance = 0.5;
  function outside(points, [x,y,w,h]) {
    return points.some(p => p.x < x - tolerance || p.y < y - tolerance ||
      p.x > x + w + tolerance || p.y > y + h + tolerance);
  }
  // Separating axes of both transformed run rectangles avoid counting
  // intersections of empty corners on rotated text.
  function overlaps(a, b) {
    for (const poly of [a, b]) {
      for (let i = 0; i < 2; i++) {
        const dx = poly[i+1].x - poly[i].x, dy = poly[i+1].y - poly[i].y;
        const dot = p => (p.x * dy - p.y * dx) / Math.hypot(dx, dy);
        const u = a.map(dot), v = b.map(dot);
        const distance = Math.min(Math.max(...u), Math.max(...v)) - Math.max(Math.min(...u), Math.min(...v));
        if (!(distance > tolerance)) return false;
      }
    }
    return true;
  }
  // Canvas estimates glyph ink before clipping. Keep words shaped together
  // (including kerning), but don't make whitespace into collision geometry.
  // These are oriented word envelopes, not a pixel intersection test.
  const ctx = document.createElement('canvas').getContext('2d');
  function inkBoxes(piece) {
    const style = getComputedStyle(piece);
    if (style.visibility !== 'visible' || style.display === 'none' || style.opacity === '0' ||
        (style.fill === 'none' && style.stroke === 'none')) return [];
    const owner = piece.closest('[textLength]');
    if (!ctx || piece.childElementCount || style.writingMode !== 'horizontal-tb' ||
        style.direction !== 'ltr' || !['auto', 'alphabetic'].includes(style.dominantBaseline) ||
        piece.closest('[rotate]') || (owner && owner !== piece && owner.childElementCount !== 1)) return null;
    for (let node = piece; node; node = node.parentElement) {
      for (const key of ['x', 'y', 'dx', 'dy']) {
        if (node[key].baseVal.numberOfItems > 1) return null;
      }
      if (node.localName === 'text') break;
    }
    let value = piece.textContent.replace(/[\r\n\t]/g, ' ');
    const n = piece.getNumberOfChars();
    if (value.length !== n) value = value.trim().replace(/ +/g, ' ');
    if (!n || value.length !== n || n > 32768) return null;
    const font = [style.fontStyle, style.fontWeight, style.fontSize, style.fontFamily].join(' ');
    if (!CSS.supports('font', font)) return null;
    ctx.font = font;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'alphabetic';
    ctx.direction = 'ltr';
    ctx.fontKerning = style.fontKerning;
    const spacing = style.letterSpacing === 'normal' ? 0 : parseFloat(style.letterSpacing);
    ctx.letterSpacing = spacing + 'px';
    let scale = 1;
    if (owner) {
      const natural = ctx.measureText(value).width;
      const target = owner.textLength.baseVal.value;
      if (!(natural > 0 && target > 0)) return null;
      if (owner.getAttribute('lengthAdjust') === 'spacingAndGlyphs') {
        scale = target / natural;
      } else if (n > 1) {
        ctx.letterSpacing = (spacing + (target - natural) / (n - 1)) + 'px';
      }
    }
    const matrix = piece.getScreenCTM();
    const boxes = [];
    for (const match of value.matchAll(/\S+/gu)) {
      const start = piece.getStartPositionOfChar(match.index);
      const m = ctx.measureText(match[0]);
      const left = start.x - scale * m.actualBoundingBoxLeft;
      const right = start.x + scale * m.actualBoundingBoxRight;
      const top = start.y - m.actualBoundingBoxAscent;
      const bottom = start.y + m.actualBoundingBoxDescent;
      if (![left, right, top, bottom].every(Number.isFinite)) return null;
      if (right <= left || bottom <= top) continue;
      boxes.push([[left, top], [right, top], [right, bottom], [left, bottom]]
        .map(([x,y]) => new DOMPoint(x,y).matrixTransform(matrix)));
    }
    return boxes;
  }

  const issues = { canvasOverflow: [], tableOverflow: [], cellOverflow: [], slotOverflow: [], collisions: [],
    inkCanvasOverflow: [], inkTableOverflow: [], inkCellOverflow: [], inkSlotOverflow: [],
    inkCollisions: [], inkUnknown: [] };
  const counts = { texts: 0, tableChecked: 0, cellChecked: 0, slotChecked: 0, inkMeasured: 0 };
  for (const kind of ['Canvas', 'Table', 'Cell', 'Slot']) {
    counts['ink' + kind + 'Checked'] = 0;
    counts['ink' + kind + 'OverflowX'] = counts['ink' + kind + 'OverflowY'] = 0;
  }
  function checkInk(kind, points, [x,y,w,h], ref) {
    if (!points) return;
    counts['ink' + kind + 'Checked']++;
    const key = 'ink' + kind + 'Overflow';
    const overX = points.some(p => p.x < x - tolerance || p.x > x + w + tolerance);
    const overY = points.some(p => p.y < y - tolerance || p.y > y + h + tolerance);
    if (overX) counts[key + 'X']++;
    if (overY) counts[key + 'Y']++;
    if (overX || overY) issues[key].push(ref);
  }
  // Transfer painters use ordinary text. Only a subset of slots are table cells.
  const coverage = [];
  if (cells !== undefined) {
    for (const [kind, inkKind, map] of [['cell', 'inkCell', cells], ['slot', 'inkSlot', bounds ?? {}]]) {
      if (!map || typeof map !== 'object' || Array.isArray(map)) return { error: 'invalid_' + kind + '_bounds' };
      const ids = Object.keys(map).sort();
      for (const id of ids) {
        const box = map[id];
        if (!safeId.test(id) || !/^slot-.+/.test(id) || !Array.isArray(box) ||
            box.length !== 4 || !box.every(Number.isFinite) || box[2] <= 0 || box[3] <= 0 ||
            !Number.isFinite(box[0] + box[2]) || !Number.isFinite(box[1] + box[3])) {
          return { error: 'invalid_' + kind + '_bounds' };
        }
      }
      counts[kind + 'Expected'] = ids.length;
      coverage.push({ kind, inkKind, ids, missing: new Set(ids), inkMissing: new Set(ids) });
    }
    issues.cellWithoutSlotBounds = coverage[0].ids.filter(id => !bounds || !Object.hasOwn(bounds, id))
      .map(slotId => ({ slotId }));
  }
  const runs = [], inkRuns = [];
  let index = 0;
  for (const el of root.querySelectorAll('text')) {
    index++;
    if (!el.textContent.trim() || getComputedStyle(el).visibility !== 'visible') continue;
    let hidden = false;
    for (let p = el; p; p = p.parentElement) {
      const style = getComputedStyle(p);
      if (style.display === 'none' || style.opacity === '0') hidden = true;
    }
    if (hidden) continue;
    const cell = el.closest('g[data-row][data-col]');
    const object = el.closest('g[id^="object-"]');
    const slot = el.closest('[id^="slot-"]');
    const ref = { index, objectId: object?.id || null, slotId: slot?.id || null };
    if (cell) ref.cellId = cell.id || null;
    const pieces = el.childElementCount && [...el.children].every(c => c.localName === 'tspan')
      ? [...el.children] : [el];
    const screen = [], words = [];
    let unknown = false;
    for (const piece of pieces) {
      if (!piece.textContent.trim()) continue;
      const points = corners(piece);
      if (!points.length) {
        if (cells !== undefined) unknown = true;
        continue;
      }
      screen.push(...points);
      const poly = project(points, canvas.inverse);
      const xs = poly.map(p => p.x);
      runs.push({ ref, poly, left: Math.min(...xs), right: Math.max(...xs), cell });
      try {
        const boxes = inkBoxes(piece);
        if (!boxes || (cells !== undefined && !boxes.length)) unknown = true;
        else for (const box of boxes) words.push(box);
      } catch {
        unknown = true;
      }
    }
    if (!screen.length) continue;
    counts.texts++;
    if (unknown) issues.inkUnknown.push(ref);
    else {
      counts.inkMeasured++;
      for (const box of words) {
        const poly = project(box, canvas.inverse);
        const xs = poly.map(p => p.x);
        inkRuns.push({ ref, poly, left: Math.min(...xs), right: Math.max(...xs) });
      }
    }
    const ink = unknown ? null : words.flat();
    const pageInk = ink && project(ink, canvas.inverse);
    checkInk('Canvas', pageInk, canvas.box, ref);
    const page = project(screen, canvas.inverse);
    if (outside(page, canvas.box)) issues.canvasOverflow.push(ref);
    if (bounds && el.id.startsWith('slot-') && Object.hasOwn(bounds, el.id)) {
      const box = bounds[el.id];
      if (!Array.isArray(box) || box.length !== 4 || !box.every(Number.isFinite) ||
          box[2] < 0 || box[3] < 0) return { error: 'invalid_slot_bounds' };
      counts.slotChecked++;
      checkInk('Slot', pageInk, box, ref);
      if (outside(page, box)) issues.slotOverflow.push(ref);
    }
    // Projected geometry and visual ink are already in root coordinates.
    const mappedCell = cells !== undefined && Object.hasOwn(cells, el.id);
    if (mappedCell) {
      const box = cells[el.id];
      counts.cellChecked++;
      checkInk('Cell', pageInk, box, ref);
      if (outside(page, box)) issues.cellOverflow.push(ref);
    }
    for (const probe of coverage) {
      probe.missing.delete(el.id);
      if (pageInk) probe.inkMissing.delete(el.id);
    }
    if (cell) {
      const table = cell.ownerSVGElement;
      const clip = el.ownerSVGElement;
      if (!mappedCell && clip === table) {
        const rect = cell.querySelector(':scope > rect');
        if (rect) {
          const { x, y, width, height } = rect.getBBox();
          counts.cellChecked++;
          checkInk('Cell', ink && project(ink, rect.getScreenCTM().inverse()), [x,y,width,height], ref);
          if (outside(project(screen, rect.getScreenCTM().inverse()), [x, y, width, height])) {
            issues.cellOverflow.push(ref);
          }
        }
      }
      for (const [kind, svg] of [['cell', clip !== table && clip], ['table', table]]) {
        if (!svg || svg === root || (mappedCell && kind === 'cell')) continue;
        const { box, inverse } = viewport(svg);
        counts[kind + 'Checked']++;
        checkInk(kind === 'cell' ? 'Cell' : 'Table', ink && project(ink, inverse), box, ref);
        if (outside(project(screen, inverse), box)) issues[kind + 'Overflow'].push(ref);
      }
    }
  }
  for (const [items, collisions] of [[runs, issues.collisions], [inkRuns, issues.inkCollisions]]) {
    items.sort((a, b) => a.left - b.left);
    const pairs = new Set();
    for (let i = 0; i < items.length; i++) {
      const a = items[i];
      for (let j = i+1; j < items.length && items[j].left < a.right - tolerance; j++) {
        const b = items[j];
        if (a.ref === b.ref) continue;
        // Unclipped table labels can collide across cells. Count them too.
        const key = [a.ref.index, b.ref.index].sort().join('-');
        if (!pairs.has(key) && overlaps(a.poly, b.poly)) {
          pairs.add(key);
          collisions.push([a.ref, b.ref]);
        }
      }
    }
  }
  for (const { kind, inkKind, missing, inkMissing } of coverage) {
    issues[kind + 'Missing'] = [...missing].map(slotId => ({ slotId }));
    issues[inkKind + 'Missing'] = [...inkMissing].map(slotId => ({ slotId }));
  }
  for (const [name, list] of Object.entries(issues)) counts[name] = list.length;
  return { counts, issues };
}

async function report(send, rows, faces = []) {
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  const tab = (method, params) => send(method, params, sessionId);
  await tab('Network.enable');
  await tab('Network.emulateNetworkConditions', {
    offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0,
  });
  const { result } = await tab('Runtime.evaluate', {
    expression: `(() => {
      const policy = document.createElement('meta');
      policy.httpEquiv = 'Content-Security-Policy';
      policy.content = "default-src 'none'; base-uri 'none'; form-action 'none'";
      document.head.append(policy);
      return window;
    })()`,
  });
  if (!Array.isArray(faces) || faces.length > 48) throw Error('Invalid font pack.');
  if (faces.length) {
    const receipt = await tab('Runtime.callFunctionOn', {
      objectId: result.objectId,
      functionDeclaration: (async function (pack) {
        const installed = [];
        for (const f of pack) {
          if (!/^[\p{L}\p{N}_ ().+-]{1,100}$/u.test(f.family) || !Number.isInteger(f.weight)
              || f.weight < 1 || f.weight > 1000 || f.data.length > 16 * 1024 * 1024) throw Error();
          const bytes = Uint8Array.from(atob(f.data), c => c.charCodeAt(0));
          const face = new FontFace(f.family, bytes, {weight: String(f.weight)});
          installed.push(await face.load());
        }
        window.reviewFonts = installed;
        return installed.length;
      }).toString(),
      arguments: [{value: faces}], awaitPromise: true, returnByValue: true,
    });
    if (receipt.result?.value !== faces.length) throw Error('Font pack failed to load.');
  }
  const aggregate = { total: {}, byView: {}, loadedFaces: faces.length };
  const pages = [];
  for (const { n, w, h, views, bounds, viewBounds, viewCells } of rows) {
    if (!Number.isSafeInteger(n) || ![w,h].every(v => Number.isFinite(v) && v > 0) ||
        !views || !Object.keys(views).length) throw Error('Invalid page metadata.');
    if (viewCells !== undefined && (!viewCells || typeof viewCells !== 'object' ||
        Array.isArray(viewCells) || Object.keys(viewCells).some(name => !Object.hasOwn(views, name)))) {
      throw Error('Page ' + n + ': invalid_view_cells');
    }
    const page = { n, views: {} };
    for (const [name, xml] of Object.entries(views)) {
      if (!['source','enhance','redesign','long','previous','medium','high','directed','generated'].includes(name) || typeof xml !== 'string') {
        throw Error('Invalid view.');
      }
      if (faces.length) {
        await tab('Runtime.evaluate', { expression: name === 'previous'
          ? 'window.reviewFonts.forEach(f => document.fonts.delete(f))'
          : 'window.reviewFonts.forEach(f => document.fonts.add(f))' });
      }
      const reply = await tab('Runtime.callFunctionOn', {
        objectId: result.objectId, functionDeclaration: inspect.toString(),
        arguments: [xml, w, h, viewBounds?.[name] ?? (name === 'source' ? bounds ?? null : null),
          ...(viewCells && Object.hasOwn(viewCells, name) ? [viewCells[name]] : [])].map(value => ({ value })),
        awaitPromise: true, returnByValue: true,
      });
      const view = reply.result.value;
      if (!view?.counts) throw Error('Page ' + n + ' ' + name + ': ' + (view?.error || 'measurement_failed'));
      page.views[name] = view;
      for (const totals of [aggregate.total, aggregate.byView[name] ??= {}]) {
        for (const [key, count] of Object.entries(view.counts)) totals[key] = (totals[key] ?? 0) + count;
      }
    }
    pages.push(page);
  }
  return { aggregate, pages };
}

async function main() {
  const [, , file, destination] = process.argv;
  if (!file) throw Error('Usage: node inspect-extracted-svg.cjs input.json [report.json]');
  let input;
  try {
    input = JSON.parse(fs.readFileSync(file === '-' ? 0 : file, 'utf8').replace(/^\uFEFF/, ''));
  } catch {
    throw Error('Cannot read input JSON.');
  }
  if (!Array.isArray(input?.rows) || !input.rows.length) throw Error('Expected nonempty rows.');
  const browser = executable();
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'inspect-extracted-svg-'));
  let child, send, exited;
  try {
    child = spawn(browser, [
      '--headless=new', '--remote-debugging-pipe', '--user-data-dir=' + profile,
      '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
      '--disable-component-update', '--disable-sync', '--disable-extensions', '--disable-default-apps',
      '--disable-domain-reliability', '--disable-quic', '--host-resolver-rules=MAP * ~NOTFOUND',
      '--proxy-server=http://127.0.0.1:0', '--proxy-bypass-list=<-loopback>', 'about:blank',
    ], { windowsHide: true, stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] });
    exited = new Promise(resolve => child.once('close', resolve));
    send = connect(child);
    const data = JSON.stringify(await report(send, input.rows, input.fonts?.faces), null, 2) + '\n';
    if (destination) {
      if (fs.existsSync(destination)) {
        const src = fs.statSync(file), dst = fs.statSync(destination);
        if (src.dev === dst.dev && src.ino === dst.ino) throw Error('Report would overwrite input.');
      }
      fs.writeFileSync(destination, data);
    } else process.stdout.write(data);
  } finally {
    if (child) {
      const kill = setTimeout(() => child.kill(), 3000);
      if (send) send('Browser.close').catch(() => {});
      await exited;
      clearTimeout(kill);
    }
    fs.rmSync(profile, { recursive: true, force: true, maxRetries: 5 });
  }
}

main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
