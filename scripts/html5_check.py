#!/usr/bin/env python3
"""Check self-contained Feishu HTML5 blocks without running their scripts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

MAX_BYTES = 1_000_000
CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "google-chrome",
    "chromium",
    "chromium-browser",
)
PROBE_SCRIPT = (
    "<script>(function(){window.__chkErr=[];window.__chkIntervals=[];"
    "var _si=window.setInterval;window.setInterval=function(){var id=_si.apply(this,arguments);"
    "window.__chkIntervals.push(id);return id;};"
    "window.addEventListener('error',function(e){window.__chkErr.push(String(e.message||e.type));},true);"
    "window.addEventListener('unhandledrejection',function(e){window.__chkErr.push(String(e.reason||'rejection'));});"
    "})();</script>"
)
HARNESS_HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>loading</title>
<style>
* { box-sizing: border-box }
body { margin: 0; padding: 12px; width: 1380px; font: 600 12px/1.4 system-ui, sans-serif; background: __BG__; color: __FG__ }
.grid { display: flex; align-items: flex-start; gap: 20px }
.col { flex: 0 0 auto }
.lbl { margin: 0 0 6px; padding: 2px 6px; display: inline-block; border-radius: 4px; background: __BADGE__; color: __FG__ }
iframe { box-sizing: content-box; display: block; border: 1px solid __BORDER__; background: transparent }
</style>
</head>
<body>
<div class="grid">
  <div class="col">
    <div class="lbl">960px · __LABEL__</div>
    <iframe id="vp960" style="width:960px;height:120px" src="/__target.html"></iframe>
  </div>
  <div class="col">
    <div class="lbl">360px · __LABEL__</div>
    <iframe id="vp360" style="width:360px;height:120px" src="/__target.html"></iframe>
  </div>
</div>
<script>
(() => {
  const theme = __THEME__;
  const needGrid = __NEED_GRID__;
  const ROOT_BG = theme === "dark" ? [18, 30, 41] : [255, 255, 255];
  const PLAY_RESET_RE = /^(?:播放|暂停|继续|play|pause|stop|复位|重置|从头开始|全部重来|reset|restart)$/i;
  const PLAY_RESET_ID_RE = /(?:^|[-_])(?:play|pause|reset|restart)(?:$|[-_])/i;
  const SKIP_TEXT_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "OPTION", "OPTGROUP", "TITLE", "TEMPLATE"]);
  const SKIP_CLIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "OPTION", "INPUT", "TEXTAREA", "SELECT", "IFRAME", "SVG"]);
  const frames = [
    ["960", document.getElementById("vp960")],
    ["360", document.getElementById("vp360")],
  ];

  const colorCanvas = document.createElement("canvas");
  colorCanvas.width = 1;
  colorCanvas.height = 1;
  const colorCtx = colorCanvas.getContext("2d", { willReadFrequently: true });

  const waitLoaded = (el, path = "/__target.html") => new Promise(resolve => {
    const ready = () => el.contentDocument && el.contentDocument.readyState === "complete" &&
      el.contentWindow.location.pathname === path;
    if (ready()) { resolve(); return; }
    el.addEventListener("load", resolve, { once: true });
  });
  const waitFonts = el => {
    const doc = el.contentDocument;
    return (doc && doc.fonts && doc.fonts.ready) ? doc.fonts.ready.catch(() => {}) : Promise.resolve();
  };
  const raf = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  const settle = () => new Promise(resolve => setTimeout(() => setTimeout(resolve, 16), 16));

  function describeNode(node) {
    const tag = (node.tagName || "node").toLowerCase();
    const id = node.id ? "#" + node.id : "";
    const cls = typeof node.className === "string" && node.className.trim()
      ? "." + node.className.trim().split(/\\s+/).slice(0, 2).join(".")
      : "";
    return `${tag}${id}${cls}`;
  }

  function parseColor(raw) {
    if (!raw || raw === "none" || raw === "transparent") return [0, 0, 0, 0];
    const s = String(raw).trim();
    let m = s.match(/^rgba?\\(\\s*([\\d.]+)\\s*[,\\s]\\s*([\\d.]+)\\s*[,\\s]\\s*([\\d.]+)(?:\\s*[,\\/]\\s*([\\d.]+)(%)?)?\\s*\\)$/i);
    if (m) {
      let a = m[4] === undefined ? 1 : parseFloat(m[4]);
      if (m[5] === "%") a /= 100;
      return [parseFloat(m[1]), parseFloat(m[2]), parseFloat(m[3]), Math.max(0, Math.min(1, a))];
    }
    m = s.match(/^color\\(\\s*srgb\\s+([-\\d.]+)\\s+([-\\d.]+)\\s+([-\\d.]+)(?:\\s*\\/\\s*([\\d.]+)(%)?)?\\s*\\)$/i);
    if (m) {
      let a = m[4] === undefined ? 1 : parseFloat(m[4]);
      if (m[5] === "%") a /= 100;
      return [
        Math.max(0, Math.min(255, parseFloat(m[1]) * 255)),
        Math.max(0, Math.min(255, parseFloat(m[2]) * 255)),
        Math.max(0, Math.min(255, parseFloat(m[3]) * 255)),
        Math.max(0, Math.min(1, a)),
      ];
    }
    if (colorCtx) {
      colorCtx.clearRect(0, 0, 1, 1);
      colorCtx.fillStyle = "rgba(0,0,0,0)";
      colorCtx.fillStyle = s;
      colorCtx.fillRect(0, 0, 1, 1);
      const d = colorCtx.getImageData(0, 0, 1, 1).data;
      return [d[0], d[1], d[2], d[3] / 255];
    }
    return [0, 0, 0, 0];
  }

  function blend(fg, alpha, bg) {
    const a = Math.max(0, Math.min(1, alpha));
    return [
      fg[0] * a + bg[0] * (1 - a),
      fg[1] * a + bg[1] * (1 - a),
      fg[2] * a + bg[2] * (1 - a),
    ];
  }

  function luminance(rgb) {
    const lin = c => {
      const s = c / 255;
      return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2]);
  }

  function contrastRatio(c1, c2) {
    const l1 = luminance(c1);
    const l2 = luminance(c2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  }

  function rgbHex(rgb) {
    return "#" + rgb.map(v => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, "0")).join("");
  }

  function extractGradientColors(bgImage) {
    if (!bgImage || bgImage === "none" || !bgImage.includes("gradient(")) return [];
    const matches = bgImage.match(/rgba?\\([^)]+\\)|color\\([^)]+\\)|#[0-9a-fA-F]{3,8}\\b/g);
    return matches ? matches.map(parseColor).filter(c => c[3] > 0) : [];
  }

  function isVisible(win, el) {
    if (!el || !el.isConnected) return false;
    const cs = win.getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return false;
    if (parseFloat(cs.opacity) === 0) return false;
    if (typeof el.checkVisibility === "function" && !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function ancestorChain(el) {
    const chain = [];
    for (let cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
      chain.push(cur);
    }
    chain.reverse();
    return chain;
  }

  function effectiveOpacity(win, el) {
    let op = 1;
    for (let cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
      const o = parseFloat(win.getComputedStyle(cur).opacity);
      if (!Number.isNaN(o)) op *= o;
    }
    return op;
  }

  function scalePremul(p, op) {
    const k = Math.max(0, Math.min(1, op));
    return [p[0] * k, p[1] * k, p[2] * k, p[3] * k];
  }

  function compositePremul(fgP, dstP) {
    const inv = 1 - fgP[3];
    return [
      fgP[0] + dstP[0] * inv,
      fgP[1] + dstP[1] * inv,
      fgP[2] + dstP[2] * inv,
      fgP[3] + dstP[3] * inv,
    ];
  }

  function nodeOwnBg(win, node) {
    const cs = win.getComputedStyle(node);
    const c = parseColor(cs.backgroundColor);
    if (c[3] > 0) return [c[0] * c[3], c[1] * c[3], c[2] * c[3], c[3]];
    const gColors = extractGradientColors(cs.backgroundImage);
    if (gColors.length > 0) {
      let r = 0, g = 0, b = 0, a = 0;
      for (const gc of gColors) {
        r += gc[0] * gc[3]; g += gc[1] * gc[3]; b += gc[2] * gc[3]; a += gc[3];
      }
      const n = gColors.length;
      return [r / n, g / n, b / n, a / n];
    }
    return [0, 0, 0, 0];
  }

  function compositeChainColors(win, el, leafFg) {
    const chain = ancestorChain(el);
    function evalFrom(idx) {
      if (idx >= chain.length) {
        const bgP = [0, 0, 0, 0];
        const fgP = leafFg ? [leafFg[0] * leafFg[3], leafFg[1] * leafFg[3], leafFg[2] * leafFg[3], leafFg[3]] : bgP;
        return { bg: bgP, fg: fgP };
      }
      const node = chain[idx];
      const cs = win.getComputedStyle(node);
      const op = Number.isNaN(parseFloat(cs.opacity)) ? 1 : parseFloat(cs.opacity);
      const own = nodeOwnBg(win, node);
      const inner = evalFrom(idx + 1);
      return {
        bg: scalePremul(compositePremul(inner.bg, own), op),
        fg: scalePremul(compositePremul(inner.fg, own), op),
      };
    }
    const res = evalFrom(0);
    const rootP = [ROOT_BG[0], ROOT_BG[1], ROOT_BG[2], 1];
    const bgOut = compositePremul(res.bg, rootP);
    const fgOut = compositePremul(res.fg, rootP);
    return { bg: bgOut.slice(0, 3), fg: fgOut.slice(0, 3) };
  }

  function compositeHtmlBg(win, el) {
    return compositeChainColors(win, el, null).bg;
  }

  function hasDirectText(node) {
    for (const child of node.childNodes) {
      if (child.nodeType === 3 && child.nodeValue && child.nodeValue.trim().length > 0) return true;
    }
    return false;
  }

  function measureState(el, stateLabel) {
    const win = el.contentWindow;
    const doc = el.contentDocument;
    const de = doc.documentElement;
    const body = doc.body;
    const scrollH = Math.max(de.scrollHeight, body ? body.scrollHeight : 0);
    el.style.height = (scrollH + 4) + "px";
    const clientW = de.clientWidth;
    const scrollW = Math.max(de.scrollWidth, body ? body.scrollWidth : 0);

    const offenders = [];
    if (scrollW > clientW + 1) {
      for (const node of doc.querySelectorAll("*")) {
        if (node === de || node === body) continue;
        const rect = node.getBoundingClientRect();
        if (rect.right > clientW + 1.5) {
          offenders.push(`${describeNode(node)}(${Math.round(rect.right)}>${clientW})`);
          if (offenders.length >= 5) break;
        }
      }
    }

    let nullSvg = 0;
    const svgOutOfBounds = [];
    const svgTextOverlaps = [];
    const contrastFailures = [];
    let minContrast = null;

    for (const svg of doc.querySelectorAll("svg")) {
      const cs = win.getComputedStyle(svg);
      if (cs.display === "none" || cs.visibility === "hidden") continue;
      if (typeof svg.checkVisibility === "function" && !svg.checkVisibility()) continue;
      const svgRect = svg.getBoundingClientRect();
      const vb = svg.getAttribute("viewBox");
      const parts = vb ? vb.trim().split(/[\\s,]+/).map(Number) : null;
      const badVb = parts !== null && (parts.length !== 4 || parts.some(Number.isNaN) || parts[2] <= 0 || parts[3] <= 0);
      if (svgRect.width <= 0 || svgRect.height <= 0 || badVb) {
        nullSvg += 1;
        continue;
      }

      const svgBg = compositeHtmlBg(win, svg);
      const rectsInOrder = [];
      const textItems = [];
      const walker = doc.createTreeWalker(svg, NodeFilter.SHOW_ELEMENT);
      let orderIdx = 0;
      let cur = walker.nextNode();
      while (cur) {
        orderIdx += 1;
        const local = cur.localName;
        if (local === "rect") {
          const rcs = win.getComputedStyle(cur);
          const rop = effectiveOpacity(win, cur);
          if (rcs.display !== "none" && rcs.visibility !== "hidden" && rop > 0) {
            const fill = parseColor(rcs.fill);
            const fop = Number.isNaN(parseFloat(rcs.fillOpacity)) ? 1 : parseFloat(rcs.fillOpacity);
            const rr = cur.getBoundingClientRect();
            if (fill[3] * fop * rop > 0 && rr.width > 0 && rr.height > 0) {
              rectsInOrder.push({ order: orderIdx, rect: rr, fill, alpha: fill[3] * fop * rop });
            }
          }
        } else if (local === "text") {
          const txt = (cur.textContent || "").trim();
          if (txt.length > 0 && isVisible(win, cur)) {
            const r = cur.getBoundingClientRect();
            textItems.push({ node: cur, order: orderIdx, rect: r, text: txt });
            if (
              r.left < svgRect.left - 4 ||
              r.right > svgRect.right + 4 ||
              r.top < svgRect.top - 4 ||
              r.bottom > svgRect.bottom + 4
            ) {
              if (svgOutOfBounds.length < 5) {
                svgOutOfBounds.push(
                  `${stateLabel}:"${txt.slice(0, 20)}"(${Math.round(r.left)},${Math.round(r.top)},${Math.round(r.right)},${Math.round(r.bottom)} vs svg ${Math.round(svgRect.left)},${Math.round(svgRect.top)},${Math.round(svgRect.right)},${Math.round(svgRect.bottom)})`
                );
              }
            }
            const tOp = effectiveOpacity(win, cur);
            if (tOp >= 0.35 && !cur.closest("[disabled], [aria-disabled='true']")) {
              const cx = (r.left + r.right) / 2;
              const cy = (r.top + r.bottom) / 2;
              let bg = svgBg.slice();
              for (const item of rectsInOrder) {
                if (item.order >= orderIdx) break;
                const br = item.rect;
                if (cx >= br.left && cx <= br.right && cy >= br.top && cy <= br.bottom) {
                  bg = blend(item.fill, item.alpha, bg);
                }
              }
              const tcs = win.getComputedStyle(cur);
              const tFill = parseColor(tcs.fill);
              const tfop = Number.isNaN(parseFloat(tcs.fillOpacity)) ? 1 : parseFloat(tcs.fillOpacity);
              const fg = blend(tFill, tFill[3] * tfop * tOp, bg);
              const cr = contrastRatio(fg, bg);
              if (minContrast === null || cr < minContrast) minContrast = cr;
              if (cr < 3.0 && contrastFailures.length < 5) {
                contrastFailures.push(
                  `${stateLabel}:svg<text>"${txt.slice(0, 18)}" cr=${cr.toFixed(2)}<3.0 fg=${rgbHex(fg)} bg=${rgbHex(bg)}`
                );
              }
            }
          }
        }
        cur = walker.nextNode();
      }

      for (let i = 0; i < textItems.length; i += 1) {
        for (let j = i + 1; j < textItems.length; j += 1) {
          const a = textItems[i];
          const b = textItems[j];
          if (a.node.contains(b.node) || b.node.contains(a.node)) continue;
          const ox = Math.min(a.rect.right, b.rect.right) - Math.max(a.rect.left, b.rect.left);
          const oy = Math.min(a.rect.bottom, b.rect.bottom) - Math.max(a.rect.top, b.rect.top);
          if (ox > 4 && oy > 3) {
            const inter = ox * oy;
            const minArea = Math.min(a.rect.width * a.rect.height, b.rect.width * b.rect.height);
            if (minArea > 0 && inter / minArea >= 0.22 && svgTextOverlaps.length < 5) {
              svgTextOverlaps.push(`${stateLabel}:"${a.text.slice(0, 16)}" vs "${b.text.slice(0, 16)}"`);
            }
          }
        }
      }
    }

    const clippedElements = [];
    for (const node of doc.querySelectorAll("*")) {
      if (node === de || node === body) continue;
      if (node.namespaceURI === "http://www.w3.org/2000/svg") continue;
      const tag = node.tagName;
      if (SKIP_TEXT_TAGS.has(tag)) continue;
      if (!isVisible(win, node)) continue;
      const cs = win.getComputedStyle(node);
      const rect = node.getBoundingClientRect();

      if (!SKIP_CLIP_TAGS.has(tag) && rect.width > 2 && rect.height > 2 && (node.textContent || "").trim().length > 0) {
        const srHidden = cs.clip === "rect(0px, 0px, 0px, 0px)" || cs.clipPath === "inset(50%)";
        if (!srHidden && node.clientWidth > 0 && node.clientHeight > 0) {
          const clipX = (cs.overflowX === "hidden" || cs.overflowX === "clip") &&
            cs.textOverflow !== "ellipsis" && node.scrollWidth > node.clientWidth + 3;
          const clipY = (cs.overflowY === "hidden" || cs.overflowY === "clip") &&
            node.scrollHeight > node.clientHeight + 4;
          if ((clipX || clipY) && clippedElements.length < 5) {
            const dims = clipX
              ? `w:${node.scrollWidth}>${node.clientWidth}`
              : `h:${node.scrollHeight}>${node.clientHeight}`;
            clippedElements.push(`${stateLabel}:${describeNode(node)}(${dims})`);
          }
        }
      }

      if (hasDirectText(node) && !node.closest("[disabled], [aria-disabled='true']")) {
        const op = effectiveOpacity(win, node);
        if (op < 0.35) continue;
        const txt = Array.from(node.childNodes)
          .filter(c => c.nodeType === 3)
          .map(c => c.nodeValue)
          .join("")
          .trim();
        if (!txt) continue;
        const fgRaw = parseColor(cs.color);
        const { bg, fg } = compositeChainColors(win, node, fgRaw);
        const cr = contrastRatio(fg, bg);
        if (minContrast === null || cr < minContrast) minContrast = cr;
        const fs = parseFloat(cs.fontSize) || 14;
        const fw = parseInt(cs.fontWeight, 10) || 400;
        const isLarge = fs >= 24 || (fs >= 18.66 && fw >= 700);
        const isCompact = tag === "CODE" || (fs <= 12.5 && txt.length <= 16);
        const req = (isLarge || isCompact) ? 3.0 : 4.5;
        if (cr < req && contrastFailures.length < 5) {
          contrastFailures.push(
            `${stateLabel}:${describeNode(node)}"${txt.slice(0, 18)}" cr=${cr.toFixed(2)}<${req.toFixed(1)} fg=${rgbHex(fg)} bg=${rgbHex(bg)}`
          );
        }
      }
    }

    const errs = Array.isArray(win.__chkErr) ? win.__chkErr : [];
    return {
      client_width: clientW,
      scroll_width: scrollW,
      scroll_height: scrollH,
      runtime_errors: errs.length,
      error_messages: errs.slice(0, 5),
      offenders,
      null_svg_viewboxes: nullSvg,
      svg_out_of_bounds: svgOutOfBounds,
      svg_text_overlaps: svgTextOverlaps,
      clipped_elements: clippedElements,
      contrast_failures: contrastFailures,
      min_contrast: minContrast === null ? null : Number(minContrast.toFixed(2)),
    };
  }

  function collectInteractiveControls(win, doc) {
    const primary = [];
    const secondary = [];
    const seen = new Set();
    for (const el of doc.querySelectorAll('[role="tab"], button:not([disabled])')) {
      if (seen.has(el)) continue;
      seen.add(el);
      if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
      if (!isVisible(win, el)) continue;
      const text = (el.textContent || "").trim();
      const aria = (el.getAttribute("aria-label") || "").trim();
      if (PLAY_RESET_RE.test(text) || PLAY_RESET_RE.test(aria) || (el.id && PLAY_RESET_ID_RE.test(el.id))) {
        continue;
      }
      if (el.getAttribute("aria-pressed") === "true" || el.getAttribute("aria-selected") === "true") {
        continue;
      }
      const isSwitch = el.getAttribute("role") === "tab" ||
        el.hasAttribute("aria-pressed") ||
        el.hasAttribute("data-plan") ||
        el.hasAttribute("data-layout") ||
        el.hasAttribute("data-mode");
      (isSwitch ? primary : secondary).push(el);
    }
    return primary.concat(secondary).slice(0, 8);
  }

  function clearNewIntervals(win, prevCount) {
    if (!Array.isArray(win.__chkIntervals)) return;
    for (let i = prevCount; i < win.__chkIntervals.length; i += 1) {
      win.clearInterval(win.__chkIntervals[i]);
    }
  }

  async function inspectFrame(el) {
    const init = measureState(el, "s0");
    const initScrollH = init.scroll_height;
    const win = el.contentWindow;
    const doc = el.contentDocument;
    const controls = collectInteractiveControls(win, doc);
    let statesChecked = 1;
    let clickedAny = false;

    const merged = {
      ...init,
      states_checked: 1,
      initial_scroll_height: initScrollH,
    };

    for (let idx = 0; idx < controls.length; idx += 1) {
      const ctrl = controls[idx];
      if (!ctrl.isConnected || ctrl.disabled || ctrl.getAttribute("aria-disabled") === "true") continue;
      if (!isVisible(win, ctrl)) continue;
      const prevIntervals = Array.isArray(win.__chkIntervals) ? win.__chkIntervals.length : 0;
      ctrl.click();
      clickedAny = true;
      await settle();
      clearNewIntervals(win, prevIntervals);
      statesChecked += 1;
      const st = measureState(el, "s" + (statesChecked - 1));
      if (st.scroll_width > merged.scroll_width) {
        merged.scroll_width = st.scroll_width;
        merged.offenders = st.offenders;
      }
      if (st.runtime_errors > merged.runtime_errors) {
        merged.runtime_errors = st.runtime_errors;
        merged.error_messages = st.error_messages;
      }
      merged.null_svg_viewboxes += st.null_svg_viewboxes;
      for (const k of ["svg_out_of_bounds", "svg_text_overlaps", "clipped_elements", "contrast_failures"]) {
        for (const item of st[k]) {
          if (merged[k].length < 5 && !merged[k].includes(item)) merged[k].push(item);
        }
      }
      if (st.min_contrast !== null && (merged.min_contrast === null || st.min_contrast < merged.min_contrast)) {
        merged.min_contrast = st.min_contrast;
      }
    }
    merged.states_checked = statesChecked;

    if (needGrid && clickedAny) {
      const reloaded = new Promise(resolve => el.addEventListener("load", resolve, { once: true }));
      el.src = "/__target.html?reset=1";
      await reloaded;
      await waitFonts(el);
      await settle();
      const d = el.contentDocument;
      const h = Math.max(d.documentElement.scrollHeight, d.body ? d.body.scrollHeight : 0);
      el.style.height = (h + 4) + "px";
      merged.scroll_height = h;
    } else {
      el.style.height = (initScrollH + 4) + "px";
      merged.scroll_height = initScrollH;
    }
    return merged;
  }

  (async () => {
    await Promise.all(frames.map(([, el]) => waitLoaded(el)));
    await Promise.all(frames.map(([, el]) => waitFonts(el)));
    await settle();
    const viewports = {};
    for (const [key, el] of frames) {
      viewports[key] = await inspectFrame(el);
    }
    await raf();
    const payload = {
      theme,
      prefers_dark: window.matchMedia("(prefers-color-scheme: dark)").matches,
      viewports,
    };
    await fetch("/__report?theme=" + encodeURIComponent(theme), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  })().finally(() => { document.title = "READY"; });
})();
</script>
</body>
</html>
"""
SHELL = ["<!doctype html>", "<html>", "<head>", "</head>", "<body>", "</body>", "</html>"]
META = {"use-iframe": "true", "html-box-height-mode": "auto", "description": None}
RESOURCES = {"src", "href", "xlink:href", "poster", "background", "action", "formaction", "ping"}
REMOTE = re.compile(r"(?:https?:)?//", re.I)
THEME = re.compile(r"@media\b[^{]*\(\s*prefers-color-scheme\s*:\s*dark\s*\)\s*[^{}]*\{|color-mix\s*\(", re.I)
QUOTED = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
CSS_LOAD = re.compile(rf"""(?:\burl\s*\(\s*|@import\s*(?=['"]))({QUOTED}|[^'"\s)]+)""", re.I)
IMAGE_SET = re.compile(rf"""image-set\s*\(((?:{QUOTED}|[^'";}}])*)""", re.I)
IMAGE_ITEM = re.compile(rf"(?:^|,)\s*({QUOTED})")
STRING = rf"{QUOTED}|`(?:\\.|[^`\\])*`"
JS_TOKEN = re.compile(rf"(?P<literal>{STRING})|//[^\n]*|/\*.*?\*/", re.S)
JS_LOAD = (
    r"""(?P<loader>\b(?:import|from)\s*(?=['"])"""
    r"""|\b(?:import|importScripts|Worker|SharedWorker|EventSource|sendBeacon)\s*\("""
    r"""|(?:\.\s*(?:src(?:set)?|href|poster)|\[\s*['"](?:src(?:set)?|href|poster)['"]\s*\])\s*=(?!=)"""
    r"""|\b(?:src(?:set)?|href|poster)\s*:\s*(?=['"`])"""
    r"""|setAttribute\s*\(\s*['"](?:src(?:set)?|href|poster)['"]\s*,)"""
    rf"\s*(?P<asset>{STRING})?"
)
JS_CODE = re.compile(
    rf"\bgetElementById\s*\(\s*(?P<id>{QUOTED})\s*\)"
    rf"|{JS_LOAD}"
    r"""|(?:\[\s*['"])?\b(?P<api>fetch|XMLHttpRequest|WebSocket)\b"""
    rf"|(?P<string>{STRING})",
    re.S,
)
INTERPOLATION = re.compile(r"\$\{([^{}]*)\}")
HTML_LOAD = re.compile(r"""<[a-z][^>]*?\s(?:src|href|srcset|poster)\s*=\s*['"]?([^'"\s>]+)""", re.I)
MEMBER = r"""\s*(?:\??\.|\[\s*['"])\s*"""
HOST = re.compile(rf"\b(?:(?:window|globalThis){MEMBER}openai|document{MEMBER}currentScript)\b|visualize")


def _uncomment(token):
    return token["literal"] or " " + "\n" * token[0].count("\n")


def _matches(pattern, text, line):
    offset = 0
    for match in pattern.finditer(text):
        line += text.count("\n", offset, match.start())
        offset = match.start()
        yield match, line


def _reject_constant(value):
    raise json.JSONDecodeError(f"invalid JSON number {value}", value, 0)


class _Block(HTMLParser):
    def __init__(self):
        super().__init__()
        self.errors = []
        self.shell = []
        self.meta = {}
        self.dark = False
        self.ids = set()
        self.references = []
        self.raw_tag = None
        self.chunks = []

    def _error(self, message, line=None):
        self.errors.append(f"line {line or self.getpos()[0]}: {message}")

    def _resource(self, context, url, line):
        url = re.sub(r"[\r\n\t]", "", url.strip())
        if not url.lower().startswith(("#", "data:", "blob:")):
            self._error(f"external resource {context}={url!r}", line)

    def handle_decl(self, decl):
        self.shell.append(f"<!{' '.join(decl.lower().split())}>")

    def handle_starttag(self, tag, attrs):
        if tag in {"html", "head", "body"}:
            self.shell.append(f"<{tag}>")
        values = dict(attrs)
        if tag == "meta" and self.shell[-1:] == ["<head>"]:
            name = (values.get("name") or "").lower()
            if name in META:
                if name in self.meta:
                    self._error(f"duplicate meta {name}")
                self.meta[name] = values.get("content")
        if tag in {"script", "style"}:
            self.raw_tag = tag
            self.line = self.getpos()[0] + self.get_starttag_text().count("\n")
            self.json_script = (values.get("type") or "").strip().lower() == "application/json"
            self.chunks = []
        for key, value in attrs:
            if not value:
                continue
            if key == "id":
                self.ids.add(value)
            elif key in RESOURCES or (tag == "object" and key == "data"):
                self._resource(f"{tag}[{key}]", value, self.getpos()[0])
            elif key in {"srcset", "imagesrcset"}:
                for candidate in re.finditer(r"(?:^|,)\s*((?:data:[^\s]+|[^,\s]+))", value, re.I):
                    self._resource(f"{tag}[{key}]", candidate[1], self.getpos()[0])
            elif key == "srcdoc" and REMOTE.search(value):
                self._error(f"external resource {tag}[{key}]={value!r}")
            elif key == "content" and (values.get("http-equiv") or "").lower() == "refresh":
                self._error(f"meta refresh {value!r}")
            elif key.startswith("on"):
                self._javascript(value, self.getpos()[0])
            elif key == "style" or "url(" in value.lower():
                self._css(value, self.getpos()[0])

    def handle_data(self, data):
        if self.raw_tag:
            self.chunks.append(data)

    def handle_endtag(self, tag):
        if tag in {"html", "head", "body"}:
            self.shell.append(f"</{tag}>")
        if tag not in {"script", "style"}:
            return
        if tag != self.raw_tag:
            self._error(f"unexpected </{tag}>")
            return
        source = "".join(self.chunks)
        self.raw_tag = None
        if tag == "style":
            self._css(source, self.line)
        elif self.json_script:
            self._json(source)
        else:
            self._javascript(source, self.line)

    def _json(self, source):
        # HTML ends a script even inside a JSON string, so the decoder may see only its prefix.
        if "</script" in source.lower():
            self._error(r"raw </script in JSON, escape < as \u003c")
        try:
            json.loads(source, parse_constant=_reject_constant)
        except json.JSONDecodeError as error:
            hint = (
                r" (possible raw </script, escape < as \u003c)" if error.msg.startswith("Unterminated string") else ""
            )
            self._error(f"invalid application/json: {error}{hint}", self.line + error.lineno - 1)

    def _css(self, source, line):
        css = re.sub(r"/\*.*?\*/", lambda m: "\n" * m[0].count("\n"), source, flags=re.S)
        self.dark |= bool(THEME.search(css))
        for image_set, start in _matches(IMAGE_SET, css, line):
            for item, number in _matches(IMAGE_ITEM, image_set[1], start):
                self._resource("CSS image-set", item[1][1:-1], number)
        for match, number in _matches(CSS_LOAD, css, line):
            self._resource("CSS", match[1].strip("'\""), number)

    def _javascript(self, source, start):
        code = JS_TOKEN.sub(_uncomment, source)
        for match, line in _matches(JS_CODE, code, start):
            if match["api"]:
                self._error(f"network API {match['api']}", line)
            elif match["id"]:
                self.references.append((match["id"][1:-1], line))
            elif match["asset"]:
                self._resource("JS", match["asset"][1:-1], line)
            elif match["loader"]:
                self._error(f"dynamic resource {match['loader']!r} requires an inline URL", line)
            else:
                literal = match["string"][1:-1]
                if match["string"].startswith("`"):
                    for part, number in _matches(INTERPOLATION, literal, line):
                        self._javascript(part[1], number)
                for resource in HTML_LOAD.finditer(literal):
                    self._resource("JS HTML", resource[1], line)
                for resource in CSS_LOAD.finditer(literal):
                    self._resource("JS CSS", resource[1].strip("'\""), line)


def check_html(source: str) -> tuple[list[str], list[str]]:
    """Return (L0_errors, L1_warnings) static diagnostics for a UTF-8 HTML5 block."""
    size = len(source.encode("utf-8"))
    if size >= MAX_BYTES:
        return [f"size {size} bytes must be < {MAX_BYTES}"], []
    block = _Block()
    block.feed(source)
    block.close()
    errors = block.errors
    warnings: list[str] = []
    if block.shell != SHELL:
        errors.append(f"expected {' '.join(SHELL)}, found {' '.join(block.shell)}")
    if block.raw_tag:
        errors.append(f"missing </{block.raw_tag}>")
    for name, expected in META.items():
        value = block.meta.get(name)
        if not value or not value.strip() or (expected and value != expected):
            errors.append(f"meta {name} requires {expected or 'nonempty content'}, got {value!r}")
    if not block.dark:
        warnings.append("missing CSS prefers-color-scheme: dark or color-mix()")
    for match in HOST.finditer(source):
        warnings.append(f"host dependency {match[0]}")
    for name, line in block.references:
        if name not in block.ids:
            errors.append(f"line {line}: getElementById missing id {name!r}")
    return errors, warnings


def _find_chrome(explicit: Path | None) -> str:
    if explicit:
        if not explicit.is_file():
            raise FileNotFoundError(f"Chrome executable not found: {explicit}")
        return str(explicit)
    for candidate in CHROME_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    raise FileNotFoundError("Chrome/Chromium executable not found; pass --chrome PATH")


def _inject_probe(html: str) -> bytes:
    match = re.search(r"<head\b[^>]*>", html, re.I)
    if match:
        pos = match.end()
        return (html[:pos] + PROBE_SCRIPT + html[pos:]).encode("utf-8")
    return (PROBE_SCRIPT + html).encode("utf-8")


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _decode_png(data: bytes) -> tuple[int, int, int, list[bytearray]]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("invalid PNG signature")
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat = bytearray()
    while pos < len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        ctype = data[pos + 4 : pos + 8]
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(">IIBBBBB", chunk)
            if bit_depth != 8 or color_type not in (2, 6) or comp != 0 or flt != 0 or interlace != 0:
                raise ValueError(f"unsupported PNG format: depth={bit_depth} type={color_type} interlace={interlace}")
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    channels = 3 if color_type == 2 else 4
    stride = width * channels
    raw = zlib.decompress(bytes(idat))
    rows: list[bytearray] = []
    offset = 0
    prev = bytearray(stride)
    for _ in range(height):
        ftype = raw[offset]
        offset += 1
        row = bytearray(raw[offset : offset + stride])
        offset += stride
        if ftype == 1:
            for i in range(channels, stride):
                row[i] = (row[i] + row[i - channels]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = row[i - channels] if i >= channels else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = row[i - channels] if i >= channels else 0
                up = prev[i]
                up_left = prev[i - channels] if i >= channels else 0
                row[i] = (row[i] + _paeth(left, up, up_left)) & 0xFF
        elif ftype != 0:
            raise ValueError(f"unsupported PNG filter type: {ftype}")
        rows.append(row)
        prev = row
    return width, height, channels, rows


def _encode_png(width: int, height: int, channels: int, rows: list[bytearray]) -> bytes:
    def chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    color_type = 2 if channels == 3 else 6
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def _to_rgba_rows(width: int, target_width: int, channels: int, rows: list[bytearray]) -> list[bytearray]:
    out: list[bytearray] = []
    for row in rows:
        if channels == 4:
            buf = bytearray(row)
        else:
            buf = bytearray(width * 4)
            for i in range(width):
                buf[i * 4 : i * 4 + 3] = row[i * 3 : i * 3 + 3]
                buf[i * 4 + 3] = 255
        if target_width > width:
            buf.extend(b"\x00\x00\x00\xff" * (target_width - width))
        out.append(buf)
    return out


def _downscale_png_max_dim(out_path: Path, width: int, height: int, max_dim: int = 1280) -> None:
    """Downscale out_path so max(width, height) <= max_dim using sips, Pillow, ffmpeg, or ImageMagick."""
    if max(width, height) <= max_dim:
        return
    sips = shutil.which("sips")
    if sips:
        subprocess.run(
            [sips, "-Z", str(max_dim), str(out_path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError:
        Image = None
    if Image is not None:
        resampling = getattr(Image, "Resampling", Image).LANCZOS
        with Image.open(out_path) as img:
            img.thumbnail((max_dim, max_dim), resampling)
            img.save(out_path)
        return
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        tmp_out = out_path.with_name(f".{out_path.stem}.scaled{out_path.suffix}")
        scale = f"scale='if(gte(iw,ih),min(iw,{max_dim}),-2)':'if(gte(iw,ih),-2,min(ih,{max_dim}))'"
        try:
            subprocess.run(
                [ffmpeg, "-y", "-i", str(out_path), "-vf", scale, str(tmp_out)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            os.replace(tmp_out, out_path)
            return
        finally:
            tmp_out.unlink(missing_ok=True)
    im_bin = shutil.which("magick") or shutil.which("convert")
    if im_bin:
        subprocess.run(
            [im_bin, str(out_path), "-resize", f"{max_dim}x{max_dim}>", str(out_path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    raise RuntimeError(
        f"cannot downscale {out_path} ({width}x{height} > {max_dim}px): "
        "none of sips, Pillow (PIL.Image), ffmpeg, or ImageMagick (magick/convert) is available"
    )


def stitch_pngs_vertical(
    top_path: Path,
    bottom_path: Path,
    out_path: Path,
    *,
    top_crop_h: int | None = None,
    bottom_crop_h: int | None = None,
) -> tuple[int, int]:
    """Decode two 8-bit RGB/RGBA PNGs and stack them vertically into out_path."""
    w1, h1, c1, rows1 = _decode_png(top_path.read_bytes())
    w2, h2, c2, rows2 = _decode_png(bottom_path.read_bytes())
    if top_crop_h is not None:
        rows1 = rows1[: max(1, min(h1, top_crop_h))]
        h1 = len(rows1)
    if bottom_crop_h is not None:
        rows2 = rows2[: max(1, min(h2, bottom_crop_h))]
        h2 = len(rows2)
    width = max(w1, w2)
    height = h1 + h2
    if c1 == c2 and w1 == w2:
        channels = c1
        merged = rows1 + rows2
    else:
        channels = 4
        merged = _to_rgba_rows(w1, width, c1, rows1) + _to_rgba_rows(w2, width, c2, rows2)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(_encode_png(width, height, channels, merged))
    _downscale_png_max_dim(out_path, width, height, max_dim=1280)
    return width, height


def _harness_bytes(theme: str, *, need_grid: bool = False) -> bytes:
    if theme == "dark":
        bg, fg, badge, border = "#0e1720", "#dbe6f2", "#1e3042", "#32495e"
        label = "Dark"
    else:
        bg, fg, badge, border = "#f2f5f8", "#1c2d3d", "#e1e8ef", "#b9c7d5"
        label = "Light"
    html = (
        HARNESS_HTML.replace("__BG__", bg)
        .replace("__FG__", fg)
        .replace("__BADGE__", badge)
        .replace("__BORDER__", border)
        .replace("__LABEL__", label)
        .replace("__THEME__", json.dumps(theme))
        .replace("__NEED_GRID__", "true" if need_grid else "false")
    )
    return html.encode("utf-8")


def build_receipt(
    data: bytes,
    reports: dict[str, dict],
    errors: list[str],
    warnings: list[str] | None = None,
) -> dict:
    """Build a quantitative SHA-256 verification receipt from browser check reports."""
    sha12 = hashlib.sha256(data).hexdigest()[:12]
    states = 0
    overflow = 0
    clip = 0
    svg_overlap = 0
    svg_oob = 0
    contrast_failures = 0
    min_contrast: dict[str, float | None] = {"light": None, "dark": None}
    for theme in ("light", "dark"):
        vps = reports.get(theme, {}).get("viewports", {})
        for info in vps.values():
            states = max(states, int(info.get("states_checked", 1)))
            if info.get("scroll_width", 0) > info.get("client_width", 0) + 1:
                overflow += 1
            clip += len(info.get("clipped_elements") or ())
            svg_overlap += len(info.get("svg_text_overlaps") or ())
            svg_oob += len(info.get("svg_out_of_bounds") or ())
            contrast_failures += len(info.get("contrast_failures") or ())
            mc = info.get("min_contrast")
            if isinstance(mc, (int, float)):
                cur = min_contrast[theme]
                min_contrast[theme] = round(float(mc), 2) if cur is None else round(min(cur, float(mc)), 2)
    status = "FAIL" if errors else ("WARN" if warnings else "PASS")
    return {
        "status": status,
        "sha256": sha12,
        "states": states,
        "overflow": overflow,
        "clip": clip,
        "svg_overlap": svg_overlap,
        "svg_oob": svg_oob,
        "contrast_failures": contrast_failures,
        "min_contrast": min_contrast,
    }


def format_receipt(receipt: dict) -> str:
    """Format a compact single-line PASS/FAIL verification receipt."""
    mc = receipt["min_contrast"]
    l_str = f"{mc['light']:.2f}" if isinstance(mc.get("light"), (int, float)) else "n/a"
    d_str = f"{mc['dark']:.2f}" if isinstance(mc.get("dark"), (int, float)) else "n/a"
    return (
        f"[{receipt['status']} sha256={receipt['sha256']} states={receipt['states']} "
        f"overflow={receipt['overflow']} clip={receipt['clip']} svg_overlap={receipt['svg_overlap']} "
        f"min_contrast(L={l_str},D={d_str})]"
    )


def check_browser(
    source: str,
    *,
    chrome: str,
    grid_out: Path | None = None,
    timeout: float = 30.0,
) -> tuple[list[str], list[str], dict]:
    """Render HTML in headless Chrome at 960px and 360px for light and dark themes, returning (errors, warnings, reports)."""
    target_bytes = _inject_probe(source)
    need_grid = grid_out is not None
    reports: dict[str, dict] = {}
    events = {"light": threading.Event(), "dark": threading.Event()}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            if parsed.path == "/__target.html":
                self._send(200, target_bytes, "text/html; charset=utf-8")
            elif parsed.path == "/__harness.html":
                theme = parse_qs(parsed.query).get("theme", ["light"])[0]
                if theme not in events:
                    self._send(404, b"not found", "text/plain")
                    return
                self._send(200, _harness_bytes(theme, need_grid=need_grid), "text/html; charset=utf-8")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:
            parsed = urlsplit(self.path)
            if parsed.path != "/__report":
                self._send(404, b"not found", "text/plain")
                return
            theme = parse_qs(parsed.query).get("theme", [""])[0]
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            payload = json.loads(body.decode("utf-8"))
            with lock:
                reports[theme] = payload
            if theme in events:
                events[theme].set()
            self._send(200, b"ok", "text/plain")

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with tempfile.TemporaryDirectory(prefix="html5_check_") as tmp:
            tmp_dir = Path(tmp)

            def run_theme(theme: str, scheme_flag: str) -> tuple[str, int, str]:
                profile = tmp_dir / f"profile_{theme}"
                url = f"http://127.0.0.1:{port}/__harness.html?theme={quote(theme)}"
                cmd = [
                    chrome,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--hide-scrollbars",
                    "--virtual-time-budget=3500",
                    "--window-size=1400,3600",
                    f"--user-data-dir={profile}",
                    f"--blink-settings=preferredColorScheme={scheme_flag}",
                    f"--screenshot={tmp_dir / f'{theme}.png'}",
                    url,
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
                return theme, proc.returncode, proc.stderr.strip()

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(run_theme, "light", "1"),
                    pool.submit(run_theme, "dark", "0"),
                ]
                run_results = [fut.result() for fut in futures]

            errors: list[str] = []
            warnings: list[str] = []
            for theme, code, stderr in run_results:
                if code != 0:
                    errors.append(f"browser[{theme}] exited {code}: {stderr[-300:]}")
                if not events[theme].wait(timeout=1.0):
                    errors.append(f"browser[{theme}] missing report")
                    continue
                report = reports[theme]
                for vp in ("960", "360"):
                    info = report.get("viewports", {}).get(vp)
                    if not info:
                        errors.append(f"browser[{theme}:{vp}] missing viewport metrics")
                        continue
                    if info["runtime_errors"] > 0:
                        detail = "; ".join(info.get("error_messages") or [])
                        errors.append(f"browser[{theme}:{vp}] runtime_errors={info['runtime_errors']} ({detail})")
                    if info["scroll_width"] > info["client_width"] + 1:
                        offenders = ", ".join(info.get("offenders") or [])
                        warnings.append(
                            f"browser[{theme}:{vp}] horizontal overflow "
                            f"{info['scroll_width']}>{info['client_width']} ({offenders})"
                        )
                    if info["null_svg_viewboxes"] > 0:
                        warnings.append(f"browser[{theme}:{vp}] null_svg_viewboxes={info['null_svg_viewboxes']}")
                    for field in ("svg_out_of_bounds", "svg_text_overlaps", "clipped_elements", "contrast_failures"):
                        items = info.get(field) or []
                        if items:
                            warnings.append(f"browser[{theme}:{vp}] {field}: {'; '.join(items)}")

            if grid_out is not None:
                top_png = tmp_dir / "light.png"
                bottom_png = tmp_dir / "dark.png"
                if top_png.is_file() and bottom_png.is_file():

                    def _crop_h(theme_key: str) -> int | None:
                        vps = reports.get(theme_key, {}).get("viewports", {})
                        heights = [v.get("scroll_height", 0) for v in vps.values()]
                        return (max(heights) + 64) if heights and max(heights) > 0 else None

                    try:
                        stitch_pngs_vertical(
                            top_png,
                            bottom_png,
                            grid_out,
                            top_crop_h=_crop_h("light"),
                            bottom_crop_h=_crop_h("dark"),
                        )
                    except (RuntimeError, subprocess.SubprocessError) as exc:
                        errors.append(f"browser screenshot downscale failed: {exc}")
                else:
                    errors.append("browser screenshot output missing")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    return errors, warnings, reports


def _resolve_grid_out(grid_out: Path | None, path: Path, total: int) -> Path | None:
    if grid_out is None:
        return None
    if total == 1:
        return grid_out
    suffix = grid_out.suffix or ".png"
    return grid_out.with_name(f"{grid_out.stem}_{path.stem}{suffix}")


def main(argv: list[str] | None = None) -> int:
    """Report L0 errors and L1 warnings per file; exit 1 on errors (or warnings under --strict)."""
    parser = argparse.ArgumentParser(
        prog="html5_check.py",
        description="校验飞书自包含 HTML5 交互块：L0 确定性损坏阻断 + L1 视觉/主题启发式告警，可选 --browser 验收。",
        epilog="""\
输入与门禁分级：
  - L0 硬拦截（errors，默认退出码 1）：HTML 骨架缺失、必选 meta 缺失、外链/网络 API、</script 注入、>1MB、getElementById 断链、浏览器运行时 JS 异常或报告缺失。
  - L1 软告警（warnings，默认退出码 0，--strict 退出码 1）：缺 prefers-color-scheme/color-mix、宿主正则推测、浏览器实测溢出/裁切/SVG 越框重叠/对比度告警。
  - --grid-out 需配合 --browser，输出单张 <=1280px 的 2x2 四宫格验收 PNG（多文件按文件名后缀区分）。
  - --json 输出结构化结果数组（path/bytes/errors/warnings，含 --browser 指标与 receipt 回执）。
退出码：0 无 L0 错误（且非 --strict 或无 L1 告警） | 1 存在 L0 错误（或 --strict 下存在 L1 告警） | 2 参数错误
示例：
  python3 scripts/html5_check.py assets/*.html
  python3 scripts/html5_check.py --browser --strict /tmp/widget.html --grid-out /tmp/widget_grid.png""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("paths", nargs="+", type=Path, help="待检查的一个或多个本地 HTML5 文件路径。")
    parser.add_argument("--json", action="store_true", help="以 JSON 数组输出检查结果。")
    parser.add_argument("--browser", action="store_true", help="启动无头 Chrome 验收 960px/360px 浅暗四态与交互态。")
    parser.add_argument("--strict", action="store_true", help="将 L1 启发式告警一并视为失败（退出码 1）。")
    parser.add_argument("--grid-out", type=Path, help="输出 2x2 四宫格验收图 PNG 路径（需配合 --browser）。")
    parser.add_argument("--chrome", type=Path, help="显式指定 Chrome/Chromium 可执行文件路径。")
    args = parser.parse_args(argv)
    if args.grid_out and not args.browser:
        parser.error("--grid-out requires --browser")
    chrome = _find_chrome(args.chrome) if args.browser else ""
    results = []
    for path in args.paths:
        data = path.read_bytes()
        browser_report: dict | None = None
        receipt: dict | None = None
        warnings: list[str] = []
        try:
            source = data.decode("utf-8")
            errors, warnings = check_html(source)
        except UnicodeDecodeError as error:
            source = None
            errors = [f"invalid UTF-8: {error}"]
        if args.browser and source is not None and not errors:
            target_grid = _resolve_grid_out(args.grid_out, path, len(args.paths))
            b_errors, b_warnings, browser_report = check_browser(source, chrome=chrome, grid_out=target_grid)
            errors.extend(b_errors)
            warnings.extend(b_warnings)
            receipt = build_receipt(data, browser_report, errors, warnings)
        item = {"path": str(path), "bytes": len(data), "errors": errors, "warnings": warnings}
        if browser_report is not None:
            item["browser"] = browser_report
        if receipt is not None:
            item["receipt"] = receipt
        results.append(item)
        if not args.json:
            status = "FAIL" if errors else ("WARN" if warnings else "OK")
            suffix = f" {format_receipt(receipt)}" if receipt is not None and not errors else ""
            print(f"{status} {path} ({len(data)} bytes){suffix}")
            for error in errors:
                print(f"  [L0-error] {error}")
            for warning in warnings:
                print(f"  [L1-warn] {warning}")
    if args.json:
        print(json.dumps(results, ensure_ascii=False))
    has_fail = any(item["errors"] for item in results)
    has_warn = any(item["warnings"] for item in results)
    return 1 if (has_fail or (args.strict and has_warn)) else 0


if __name__ == "__main__":
    raise SystemExit(main())
