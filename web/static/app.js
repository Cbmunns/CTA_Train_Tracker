/* Zero-dependency SVG + Glass UI client:
 * - Hybrid 3+5 floating glass chrome + Dark Mode + Type C Mini Railcar Capsules
 * - Exact main-branch dynamic corridors, Loop chevrons, transfer pills, and cta_labels.py
 * - 60fps Smooth interpolation with stationary, same-color-avoiding callouts
 */
(() => {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs = {}, parent = null) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  };
  const $ = (id) => document.getElementById(id);
  const escHtml = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  // Core application state
  let NET = null;
  let SCENE = null;
  let STATE = null;
  let stationById = new Map();
  let trainByKey = new Map();
  let sceneTrackSegs = []; // [route, x0, y0, x1, y1, minX, minY, maxX, maxY]

  const visibleLines = new Set();
  const pinnedStations = new Set();
  const LABEL_MODES = ["Auto", "All", "Off"];
  let labelMode = "Auto";
  let selectedTrainKey = null;
  let hoveredTrainKey = null;
  let selectedStationId = null;
  let sortCol = "line";
  let sortAsc = true;
  let pollTimer = null;
  let sceneTimer = null;
  let sceneSeq = 0;
  let stateSeq = 0;
  let activeWheelAt = 0;
  let lastBunchSig = "";
  let lastRingSig = "";

  const ZOOM_MIN = 0.95;
  const ZOOM_MAX = 12.0;
  const COS_CHICAGO = Math.cos((41.88 * Math.PI) / 180);

  let cam = { lat: 41.8965, lon: -87.755, zoom: 1.0 };
  let drag = null;

  const svg = $("map-svg");
  const vpGroup = $("viewport");
  const callout = $("callout");

  const LINE_SHORT_BADGE = {
    red: "R", blue: "B", brn: "Br", g: "G", org: "O", p: "P", pink: "Pk", y: "Y",
  };
  const DARK_LINE_INK = {
    red: "#ff6b81", blue: "#4cc9ff", brn: "#d99262", g: "#4ade80",
    org: "#ff8666", p: "#b893ff", pink: "#f49fc2", y: "#fde047",
  };
  let isDark = (() => {
    try { return localStorage.getItem("cta-theme") === "dark"; } catch (_) { return false; }
  })();
  const lineTextInk = (code, hex) => (isDark ? (DARK_LINE_INK[code] || hex) : (code === "y" ? "#a16207" : hex));

  // Callout & 60fps animation state
  const CALLOUT_DIRS = [0, 180, -90, 90, -35, 35, -145, 145, -60, 60, -120, 120, -20, 20, -160, 160]
    .map((d) => [Math.cos((d * Math.PI) / 180), Math.sin((d * Math.PI) / 180)]);
  const CALLOUT_GAPS = [20, 34, 52, 74, 98, 128, 164];
  let calloutState = null; // { targetId, sx, sy, routes, accent, box: [x0,y0,x1,y1] }
  const animMap = new Map();
  let rafId = null;
  let lastSmoothTick = 0;

  // ---------------------------------------------------------------------------
  // Theme & Viewport Math
  // ---------------------------------------------------------------------------
  function applyTheme(dark, rerender = true) {
    isDark = !!dark;
    document.documentElement.dataset.theme = isDark ? "dark" : "light";
    try { localStorage.setItem("cta-theme", isDark ? "dark" : "light"); } catch (_) {}
    const dot = $("land-dot-circle");
    if (dot) dot.setAttribute("fill", isDark ? "#334155" : "#cbd5e1");
    const ico = $("theme-ico");
    if (ico) {
      ico.innerHTML = isDark
        ? `<circle cx="8" cy="8" r="3.1" fill="none" stroke="currentColor" stroke-width="1.45"/><path d="M8 1.6v1.8M8 12.6v1.8M1.6 8h1.8M12.6 8h1.8M3.5 3.5l1.3 1.3M11.2 11.2l1.3 1.3M12.5 3.5l-1.3 1.3M4.8 11.2l-1.3 1.3" stroke="currentColor" stroke-width="1.35" stroke-linecap="round"/>`
        : `<path d="M12.6 9.8A5 5 0 0 1 6.2 3.4a5.2 5.2 0 1 0 6.4 6.4Z" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round"/>`;
    }
    const btn = $("btn-theme");
    if (btn) btn.title = isDark ? "Switch to Light mode" : "Switch to Dark mode";
    if (rerender && SCENE) {
      lastBunchSig = "";
      lastRingSig = "";
      renderScene();
      renderAll();
    }
  }

  function stageSize() {
    const r = $("map-stage").getBoundingClientRect();
    return { w: Math.max(300, Math.round(r.width)), h: Math.max(300, Math.round(r.height)) };
  }

  function openCanvasMetrics(w, h) {
    const dr = $("drawer");
    const leftEdge = 120;
    const rightEdge = dr.classList.contains("collapsed")
      ? w - 16
      : Math.max(leftEdge + 260, dr.getBoundingClientRect().left - $("map-stage").getBoundingClientRect().left);
    return {
      leftEdge,
      rightEdge,
      openW: Math.max(200, rightEdge - leftEdge),
      openH: Math.max(200, h - 116),
      openCx: (leftEdge + rightEdge) * 0.5,
      openCy: (60 + (h - 56)) * 0.5,
    };
  }

  function viewportScaleFor(w, h, zoom) {
    const lonSpan = (NET.world.lon_max - NET.world.lon_min) * COS_CHICAGO;
    const latSpan = NET.world.lat_max - NET.world.lat_min;
    const base = Math.min((w - 80) / lonSpan, (h - 70) / latSpan);
    return { scale: base * zoom, lonScale: base * zoom * COS_CHICAGO };
  }

  function shiftedCenterLon(targetLon, w, h, zoom) {
    const { lonScale } = viewportScaleFor(w, h, zoom);
    const { openCx } = openCanvasMetrics(w, h);
    return targetLon + ((w * 0.5) - openCx) / lonScale;
  }

  const clampZoom = (z) => Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, z));

  function clampCamera(c = cam) {
    if (!NET || !NET.world.track_bounds) return c;
    c.zoom = clampZoom(c.zoom);
    const { w, h } = stageSize();
    const { openW, openH, openCx, openCy } = openCanvasMetrics(w, h);
    const { scale, lonScale } = viewportScaleFor(w, h, c.zoom);
    const b = NET.world.track_bounds;

    const targetLon = c.lon + (openCx - w * 0.5) / lonScale;
    const targetLat = c.lat - (openCy - h * 0.5) / scale;
    const halfVisLon = Math.max(0, (openW * 0.48) / lonScale);
    const halfVisLat = Math.max(0, (openH * 0.48) / scale);
    const minLon = b.lon_min + halfVisLon, maxLon = b.lon_max - halfVisLon;
    const minLat = b.lat_min + halfVisLat, maxLat = b.lat_max - halfVisLat;

    const clLon = minLon <= maxLon ? Math.max(minLon, Math.min(maxLon, targetLon)) : (b.lon_min + b.lon_max) * 0.5;
    const clLat = minLat <= maxLat ? Math.max(minLat, Math.min(maxLat, targetLat)) : (b.lat_min + b.lat_max) * 0.5;
    c.lon = clLon - (openCx - w * 0.5) / lonScale;
    c.lat = clLat + (openCy - h * 0.5) / scale;
    return c;
  }

  function setDefaultCam() {
    const { w, h } = stageSize();
    cam.zoom = 1.0;
    cam.lat = NET.world.center_lat;
    cam.lon = shiftedCenterLon(NET.world.center_lon, w, h, cam.zoom);
    clampCamera();
  }

  function setLoopCam() {
    const { w, h } = stageSize();
    cam.zoom = clampZoom(NET.world.loop_zoom);
    cam.lat = NET.world.loop_lat;
    cam.lon = shiftedCenterLon(NET.world.loop_lon, w, h, cam.zoom);
    clampCamera();
  }

  function zoomAtPoint(px, py, nextZoom) {
    const { w, h } = stageSize();
    const clamped = clampZoom(nextZoom);
    if (Math.abs(clamped - cam.zoom) < 1e-4) return;
    const cur = viewportScaleFor(w, h, cam.zoom);
    const latB = cam.lat - (py - h * 0.5) / cur.scale;
    const lonB = cam.lon + (px - w * 0.5) / cur.lonScale;
    cam.zoom = clamped;
    const nxt = viewportScaleFor(w, h, cam.zoom);
    cam.lat = latB + (py - h * 0.5) / nxt.scale;
    cam.lon = lonB - (px - w * 0.5) / nxt.lonScale;
    clampCamera();
    applyInstantPreviewTransform();
    refreshScene(false);
  }

  function viewQueryString(includeMode = false) {
    const { w, h } = stageSize();
    const routes = NET.route_order.filter((c) => visibleLines.has(c)).join(",");
    const qs = new URLSearchParams({
      w: String(w),
      h: String(h),
      lat: cam.lat.toFixed(6),
      lon: cam.lon.toFixed(6),
      zoom: cam.zoom.toFixed(4),
      routes,
    });
    if (includeMode) qs.set("sta_mode", labelMode);
    return qs.toString();
  }

  function applyInstantPreviewTransform() {
    if (!SCENE) return;
    const sz = cam.zoom / SCENE.zoom;
    const tx = (SCENE.lon - cam.lon) * SCENE.scale_lon * sz;
    const ty = -(SCENE.lat - cam.lat) * SCENE.scale_lat * sz;
    const cx = SCENE.w * 0.5, cy = SCENE.h * 0.5;
    if (Math.abs(sz - 1) < 1e-4) {
      vpGroup.setAttribute("transform", `translate(${tx.toFixed(2)} ${ty.toFixed(2)})`);
    } else {
      vpGroup.setAttribute(
        "transform",
        `translate(${(cx + tx).toFixed(2)} ${(cy + ty).toFixed(2)}) scale(${sz.toFixed(4)}) translate(${(-cx).toFixed(2)} ${(-cy).toFixed(2)})`
      );
    }
  }

  // ---------------------------------------------------------------------------
  // Formatting & Indexing Helpers
  // ---------------------------------------------------------------------------
  function compactEta(t) {
    const s = Math.max(0, Math.round(t.eta_sec));
    if (t.eta_sec >= 90000) return t.is_delayed ? "Delayed" : (t.is_approaching ? "Due" : "—");
    let base;
    if (t.is_approaching || s <= 30) base = s <= 0 ? "Due" : `Due ${s}s`;
    else if (s < 60) base = `${s}s`;
    else base = `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
    return t.is_delayed ? `${base} Dly` : base;
  }

  const formatCompactAge = (ageTxt) => String(ageTxt || "").replace(/\s*ago$/i, "");
  const formatDayQuota = (n) => (n >= 1000 ? `${Math.round(n / 1000)}k` : String(n));
  const ptsAttr = (pts) => pts.map((p) => `${p[0]},${p[1]}`).join(" ");
  const mapTkAnchor = (a) => {
    const s = String(a || "w").toLowerCase();
    return s.includes("e") ? "end" : (s.includes("w") ? "start" : "middle");
  };

  function ingestState(nextState, snapAnim = false) {
    STATE = nextState;
    trainByKey = new Map();
    if (STATE && STATE.trains) {
      for (const tr of STATE.trains) trainByKey.set(tr.key, tr);
    }
    syncAnimTargets(snapAnim);
  }

  // ---------------------------------------------------------------------------
  // Static Scene Rendering
  // ---------------------------------------------------------------------------
  async function refreshScene(immediate = false) {
    clearTimeout(sceneTimer);
    const run = async () => {
      if (!NET) return;
      clampCamera();
      const mySeq = ++sceneSeq;
      const myStateSeq = ++stateSeq;
      const res = await fetch(`/api/scene?${viewQueryString(true)}&include_state=1`, { cache: "no-store" });
      if (mySeq !== sceneSeq || !res.ok) return;
      const payload = await res.json();
      if (mySeq !== sceneSeq) return;
      SCENE = payload.scene;
      lastBunchSig = "";
      lastRingSig = "";
      if (myStateSeq >= stateSeq && payload.state) ingestState(payload.state, true);
      svg.setAttribute("viewBox", `0 0 ${SCENE.w} ${SCENE.h}`);
      renderScene();
      renderAll();
      vpGroup.setAttribute("transform", "");
    };
    if (immediate) await run();
    else sceneTimer = setTimeout(run, 110);
  }

  function rebuildSceneIndexes() {
    stationById = new Map();
    for (const s of SCENE.stations) stationById.set(s.id, s);
    sceneTrackSegs = [];
    for (const [code, polys] of Object.entries(SCENE.tracks || {})) {
      for (const pts of polys) {
        for (let i = 0; i < pts.length - 1; i++) {
          const p0 = pts[i], p1 = pts[i + 1];
          sceneTrackSegs.push([
            code, p0[0], p0[1], p1[0], p1[1],
            Math.min(p0[0], p1[0]), Math.min(p0[1], p1[1]),
            Math.max(p0[0], p1[0]), Math.max(p0[1], p1[1]),
          ]);
        }
      }
    }
  }

  function renderScene() {
    if (!SCENE) return;
    rebuildSceneIndexes();
    const lw = SCENE.line_width;

    // Subtle full-bleed dot land pattern
    const gGrid = $("layer-grid");
    gGrid.innerHTML = "";
    el("rect", { x: -1200, y: -1200, width: SCENE.w + 2400, height: SCENE.h + 2400, fill: "url(#land-dots)" }, gGrid);

    // Lake Michigan & Chicago River
    const gWater = $("layer-water");
    gWater.innerHTML = "";
    if (SCENE.lake_polygon.length >= 3) {
      el("polygon", {
        points: ptsAttr(SCENE.lake_polygon),
        fill: isDark ? "#0d2238" : "#e8f3fa",
        stroke: isDark ? "#1e4468" : "#c2dcef", "stroke-width": 1.3,
      }, gWater);
    }
    for (const seg of SCENE.river_lines) {
      el("polyline", {
        points: ptsAttr(seg), fill: "none", stroke: isDark ? "#153454" : "#d4e8f5",
        "stroke-width": SCENE.river_w, "stroke-linecap": "round", "stroke-linejoin": "round",
      }, gWater);
    }

    // Geographic labels (hidden inside Loop zoom)
    const gGeo = $("layer-geo-labels");
    gGeo.innerHTML = "";
    if (SCENE.zoom < 2.6) {
      for (const g of SCENE.geo_labels) {
        const t = el("text", {
          x: g.x, y: g.y, "text-anchor": "middle", "font-size": g.size,
          class: g.text === "LAKE MICHIGAN" ? "geo-label lake" : "geo-label",
        }, gGeo);
        t.textContent = g.text;
      }
    }

    // Concentric rounded corridor tracks
    const gTracks = $("layer-tracks");
    gTracks.innerHTML = "";
    const trFrag = document.createDocumentFragment();
    const haloCol = isDark ? "#0b1220" : "#f8fafc";
    for (const code of NET.draw_order) {
      const segs = SCENE.tracks[code];
      if (!segs || !segs.length) continue;
      const col = NET.lines[code].color;
      for (const pts of segs) {
        el("polyline", {
          points: ptsAttr(pts), fill: "none", stroke: haloCol, "stroke-width": lw + 2,
          "stroke-linecap": "round", "stroke-linejoin": "round",
        }, trFrag);
      }
      for (const pts of segs) {
        if (code === "y") {
          el("polyline", {
            points: ptsAttr(pts), fill: "none", stroke: isDark ? "#ca8a04" : "#9a7b00", "stroke-width": lw,
            "stroke-linecap": "round", "stroke-linejoin": "round",
          }, trFrag);
          el("polyline", {
            points: ptsAttr(pts), fill: "none", stroke: col, "stroke-width": Math.max(1, lw - 2),
            "stroke-linecap": "round", "stroke-linejoin": "round",
          }, trFrag);
        } else {
          el("polyline", {
            points: ptsAttr(pts), fill: "none", stroke: col, "stroke-width": lw,
            "stroke-linecap": "round", "stroke-linejoin": "round",
          }, trFrag);
        }
      }
    }
    gTracks.appendChild(trFrag);

    // One-way Loop chevrons
    const gArrows = $("layer-loop-arrows");
    gArrows.innerHTML = "";
    for (const a of SCENE.loop_arrows) {
      const cs = a.size;
      const grp = el("g", { transform: `translate(${a.x} ${a.y}) rotate(${a.angle})` }, gArrows);
      el("polyline", {
        points: `${(-cs * 0.52).toFixed(2)},${(-cs * 0.62).toFixed(2)} ${(cs * 0.52).toFixed(2)},0 ${(-cs * 0.52).toFixed(2)},${(cs * 0.62).toFixed(2)}`,
        fill: "none", stroke: "#ffffff", "stroke-width": a.sw,
        "stroke-linecap": "round", "stroke-linejoin": "round",
      }, grp);
    }

    // Loop Red <-> Blue pedestrian links
    const gXfer = $("layer-transfers");
    gXfer.innerHTML = "";
    for (const lk of SCENE.transfer_links) {
      el("polyline", {
        points: ptsAttr(lk.points), fill: "none",
        stroke: lk.kind === "solid" ? (isDark ? "#e2e8f0" : "#0f172a") : (isDark ? "#94a3b8" : "#64748b"),
        "stroke-width": lk.sw,
        "stroke-dasharray": lk.kind === "dashed" ? "3,3" : "",
        "stroke-linecap": "round",
      }, gXfer);
    }

    // Station nodes & transfer pills (click handled via delegation on #layer-stations)
    const gSta = $("layer-stations");
    gSta.innerHTML = "";
    const staFrag = document.createDocumentFragment();
    const staFill = isDark ? "#0f172a" : "#ffffff";
    const staInk = isDark ? "#e2e8f0" : "#0f172a";
    for (const s of SCENE.stations) {
      const nodeG = el("g", { class: "sta-node", "data-sid": s.id }, staFrag);
      if (s.is_pill) {
        el("line", {
          x1: s.pa[0], y1: s.pa[1], x2: s.pb[0], y2: s.pb[1],
          stroke: staInk, "stroke-width": s.pill_outer + 2.6, "stroke-linecap": "round",
        }, nodeG);
        el("line", {
          x1: s.pa[0], y1: s.pa[1], x2: s.pb[0], y2: s.pb[1],
          stroke: staFill, "stroke-width": Math.max(1.5, s.pill_outer - 0.6), "stroke-linecap": "round",
        }, nodeG);
      } else {
        const col = (s.is_terminal || s.is_transfer) ? staInk : NET.lines[s.lines[0]].color;
        el("circle", {
          cx: s.x, cy: s.y, r: s.r, fill: staFill, stroke: col,
          "stroke-width": (s.is_terminal || s.is_transfer) ? 2.0 : 1.5,
        }, nodeG);
      }
    }
    gSta.appendChild(staFrag);

    // Collision-free station labels (engine/cta_labels.py; clicks delegated on #layer-labels)
    const gLbl = $("layer-labels");
    gLbl.innerHTML = "";
    const lblFrag = document.createDocumentFragment();
    for (const item of SCENE.labels) {
      if (!item.leader) continue;
      const [bx0, by0, bx1, by1] = item.box;
      el("line", {
        x1: item.sx, y1: item.sy,
        x2: Math.max(bx0, Math.min(bx1, item.sx)),
        y2: Math.max(by0, Math.min(by1, item.sy)),
        stroke: "#94a3b8", "stroke-width": 1, "stroke-dasharray": "2,2",
      }, lblFrag);
    }

    for (const item of SCENE.labels) {
      if (item.angle !== 0) {
        const row = item.rows[0];
        const attrs = {
          x: 0, y: 0,
          transform: `translate(${item.ax} ${item.ay}) rotate(${-item.angle})`,
          "text-anchor": mapTkAnchor(item.anchor),
          "dominant-baseline": "middle",
          "font-size": item.font_px,
          "font-weight": row.bold ? 700 : 600,
          fill: isDark ? (item.is_multi ? lineTextInk(row.line, row.color) : "#e2e8f0") : row.color,
          class: "sta-text-rot",
        };
        if (row.sid) attrs["data-sid"] = row.sid;
        const t = el("text", attrs, lblFrag);
        t.textContent = row.text;
        if (row.sid) t.style.cursor = "pointer";
      } else {
        const [bx0, by0, bx1, by1] = item.box;
        el("rect", {
          x: bx0, y: by0, width: Math.max(1, bx1 - bx0), height: Math.max(1, by1 - by0),
          rx: item.is_multi ? 3.5 : 2.5,
          fill: isDark
            ? (item.is_multi ? "rgba(15,23,42,0.95)" : "rgba(11,18,32,0.88)")
            : (item.is_multi ? "rgba(255,255,255,0.96)" : "rgba(248,250,252,0.88)"),
          stroke: item.is_multi ? (isDark ? "#475569" : "#cbd5e1") : "none",
          "stroke-width": item.is_multi ? 1 : 0,
        }, lblFrag);
        for (let rIdx = 0; rIdx < item.rows.length; rIdx++) {
          const row = item.rows[rIdx];
          const rowCy = by0 + 2.0 + (rIdx + 0.5) * item.line_h;
          let tx = bx0 + 3.0;
          if (item.is_multi) {
            el("circle", {
              cx: bx0 + 6.0, cy: rowCy, r: 2.8,
              fill: NET.lines[row.line].color,
              stroke: row.line === "y" ? "#713f12" : "none",
              "stroke-width": row.line === "y" ? 0.8 : 0,
            }, lblFrag);
            tx = bx0 + item.swatch_w + 2.0;
          }
          const attrs = {
            x: tx, y: rowCy, "dominant-baseline": "central",
            "font-size": item.font_px,
            "font-weight": row.bold ? 700 : 600,
            fill: isDark ? (item.is_multi ? lineTextInk(row.line, row.color) : "#e2e8f0") : row.color,
            class: "sta-text",
          };
          if (row.sid) attrs["data-sid"] = row.sid;
          const t = el("text", attrs, lblFrag);
          t.textContent = row.text;
          if (row.sid) t.style.cursor = "pointer";
        }
      }
    }

    // Pinned labels when labelMode === "Off"
    if (labelMode === "Off" && pinnedStations.size > 0) {
      for (const s of SCENE.stations) {
        if (!pinnedStations.has(s.id)) continue;
        const txt = s.name.split(" (")[0];
        const estW = txt.length * 6.4 + 8;
        const estH = 16;
        const placed = chooseClearBox(s.x, s.y, estW, estH, s.lines, 18);
        const bx = placed.x, by = placed.y;
        if (Math.hypot((bx + estW * 0.5) - s.x, (by + estH * 0.5) - s.y) > 18) {
          el("line", {
            x1: s.x, y1: s.y,
            x2: Math.max(bx, Math.min(bx + estW, s.x)),
            y2: Math.max(by, Math.min(by + estH, s.y)),
            stroke: "#94a3b8", "stroke-width": 1, "stroke-dasharray": "2,2",
          }, lblFrag);
        }
        el("rect", {
          x: bx, y: by, width: estW, height: estH, rx: 3,
          fill: isDark ? "rgba(15,23,42,0.92)" : "rgba(248,250,252,0.92)",
          stroke: isDark ? "#475569" : "#cbd5e1", "stroke-width": 0.8,
        }, lblFrag);
        const t = el("text", {
          x: bx + 4, y: by + estH * 0.5 + 0.5, "dominant-baseline": "central",
          "font-size": 10.5, "font-weight": 700, fill: isDark ? "#f1f5f9" : "#0f172a",
          class: "sta-text", "data-sid": s.id,
        }, lblFrag);
        t.textContent = txt;
        t.style.cursor = "pointer";
      }
    }
    gLbl.appendChild(lblFrag);
  }

  // ---------------------------------------------------------------------------
  // Dynamic Overlays & Type C Railcars
  // ---------------------------------------------------------------------------
  function renderBunching() {
    if (!STATE || !SCENE) return;
    const active = STATE.show_bunching
      ? STATE.bunched_edges.filter((b) => visibleLines.has(b.route) && b.points.length >= 2)
      : [];
    const sig = `${isDark ? 1 : 0}|${SCENE.line_width}|${active.map((b) => `${b.route}:${b.from}>${b.to}`).join(",")}`;
    if (sig === lastBunchSig) return;
    lastBunchSig = sig;

    const gB = $("layer-bunching");
    const gA = $("layer-bunching-arrows");
    gB.innerHTML = gA.innerHTML = "";
    if (!active.length) return;

    const lw = SCENE.line_width;
    const bFrag = document.createDocumentFragment();
    const aFrag = document.createDocumentFragment();
    for (const b of active) {
      const pa = ptsAttr(b.points);
      el("polyline", { points: pa, fill: "none", stroke: "#0f172a", "stroke-width": lw + 12, "stroke-linecap": "round", "stroke-linejoin": "round", "stroke-opacity": 0.20 }, bFrag);
      el("polyline", { points: pa, fill: "none", stroke: "#efff00", "stroke-width": lw + 10, "stroke-linecap": "round", "stroke-linejoin": "round", filter: "url(#bunch-glow)" }, bFrag);
      el("polyline", { points: pa, fill: "none", stroke: isDark ? "#0b1220" : "#ffffff", "stroke-width": lw + 2, "stroke-linecap": "round", "stroke-linejoin": "round" }, bFrag);
      el("polyline", { points: pa, fill: "none", stroke: NET.lines[b.route].color, "stroke-width": lw, "stroke-linecap": "round", "stroke-linejoin": "round" }, bFrag);
      if (b.mid) {
        const [mx, my, nx, ny] = b.mid;
        const tx = mx + nx * 6, ty = my + ny * 6;
        const sx = mx + nx * 28, sy = my + ny * 28;
        el("line", { x1: sx, y1: sy, x2: tx, y2: ty, stroke: "#0f172a", "stroke-width": 5, "stroke-linecap": "round" }, aFrag);
        el("line", { x1: sx, y1: sy, x2: tx, y2: ty, stroke: "#efff00", "stroke-width": 2.8, "stroke-linecap": "round" }, aFrag);
        const ang = Math.atan2(ty - sy, tx - sx) * 180 / Math.PI;
        const tip = el("g", { transform: `translate(${tx} ${ty}) rotate(${ang})` }, aFrag);
        el("polygon", { points: "2,0 -6.5,-4.4 -6.5,4.4", fill: "#efff00", stroke: "#0f172a", "stroke-width": 1.0 }, tip);
      }
    }
    gB.appendChild(bFrag);
    gA.appendChild(aFrag);
  }

  function renderSelectedStationRings() {
    const tr = (STATE && SCENE && selectedTrainKey) ? trainByKey.get(selectedTrainKey) : null;
    const sig = tr ? `${tr.nearest_id}|${tr.next_id}` : "";
    if (sig === lastRingSig) return;
    lastRingSig = sig;

    const gR = $("layer-station-rings");
    gR.innerHTML = "";
    if (!tr) return;
    for (const [sid, col] of [[tr.nearest_id, NET.colors.nearest_ring], [tr.next_id, NET.colors.next_ring]]) {
      const s = stationById.get(sid);
      if (!s) continue;
      if (s.is_pill) {
        el("line", { x1: s.pa[0], y1: s.pa[1], x2: s.pb[0], y2: s.pb[1], stroke: col, "stroke-width": s.pill_outer + 7.5, "stroke-dasharray": "4,3", "stroke-linecap": "round", fill: "none" }, gR);
        el("line", { x1: s.pa[0], y1: s.pa[1], x2: s.pb[0], y2: s.pb[1], stroke: "#ffffff", "stroke-width": s.pill_outer + 2.5, "stroke-linecap": "round", fill: "none" }, gR);
      } else {
        el("circle", { cx: s.x, cy: s.y, r: s.r + 4.5, fill: "none", stroke: col, "stroke-width": 2.4, "stroke-dasharray": "3.5,2.5" }, gR);
      }
    }
  }

  /** Concept C · Mini Railcar Capsule (rounded tail + flatter 'L' cab front). */
  function railcarPath(L, H, pad = 0) {
    const x0 = -(L / 2 + pad), x1 = L / 2 + pad;
    const y0 = -(H / 2 + pad), y1 = H / 2 + pad;
    const h = H + pad * 2;
    const rBack = h / 2;
    const rFront = Math.min(h * 0.27, 3.3 + pad * 0.45);
    return `M ${x0 + rBack} ${y0} L ${x1 - rFront} ${y0} Q ${x1} ${y0} ${x1} ${y0 + rFront} L ${x1} ${y1 - rFront} Q ${x1} ${y1} ${x1 - rFront} ${y1} L ${x0 + rBack} ${y1} A ${rBack} ${rBack} 0 0 1 ${x0 + rBack} ${y0} Z`;
  }

  function renderTrains() {
    const gT = $("layer-trains");
    gT.innerHTML = "";
    if (!STATE || !SCENE) return;

    const vis = STATE.trains.filter((t) => visibleLines.has(t.route));
    const lw = SCENE.line_width;
    const showTimer = SCENE.zoom >= NET.thresholds.counter_min_zoom;
    const carLen = showTimer ? Math.max(29, lw * 5.2) : Math.max(17, lw * 4.4);
    const carWid = showTimer ? Math.max(13.8, lw * 2.45) : Math.max(9.5, lw * 2.25);
    const touchDistSq = (carLen * 0.85) ** 2;

    const overlapSet = new Set();
    for (let i = 0; i < vis.length; i++) {
      const a = vis[i];
      for (let j = i + 1; j < vis.length; j++) {
        const b = vis[j];
        if (a.route !== b.route) continue;
        const dx = a.x - b.x, dy = a.y - b.y;
        if (dx * dx + dy * dy <= touchDistSq) { overlapSet.add(a.key); overlapSet.add(b.key); }
      }
    }

    const frag = document.createDocumentFragment();
    for (const tr of vis) {
      const isSel = tr.key === selectedTrainKey;
      const isHov = tr.key === hoveredTrainKey;
      const isOv = overlapSet.has(tr.key);
      const anim = (STATE.smooth_mode && animMap.get(tr.key)) || null;
      const bx = anim ? anim.x : tr.x;
      const by = anim ? anim.y : tr.y;
      const bhdg = anim ? anim.hdg : tr.heading;
      const rad = (bhdg - 90) * Math.PI / 180;
      const cosR = Math.cos(rad), sinR = Math.sin(rad);

      const scaleBoost = (isSel || isHov) ? 1.12 : 1.0;
      const L = (isOv ? carLen * 0.86 : carLen) * scaleBoost;
      const W = (isOv ? carWid * 0.88 : carWid) * scaleBoost;
      const off = isOv ? W * 0.50 : 0;
      const ox = -sinR * off, oy = cosR * off;
      const cx = bx + ox, cy = by + oy;

      const g = el("g", { class: "train-g", "data-key": tr.key, "data-ox": ox.toFixed(2), "data-oy": oy.toFixed(2) }, frag);
      const rotG = el("g", { transform: `translate(${cx.toFixed(2)} ${cy.toFixed(2)}) rotate(${(bhdg - 90).toFixed(1)})` }, g);

      if (isSel || isHov) {
        el("path", { d: railcarPath(L, W, 2.8), fill: "none", stroke: isDark ? "#f8fafc" : "#0f172a", "stroke-width": 2.2 }, rotG);
      } else if (tr.is_holding) {
        el("path", { d: railcarPath(L, W, 3.0), fill: "none", stroke: isDark ? "#fbbf24" : "#d97706", "stroke-width": 2.0, "stroke-dasharray": "3.2,2.1", "stroke-linecap": "round" }, rotG);
      } else if (tr.is_delayed) {
        el("path", { d: railcarPath(L, W, 2.8), fill: isDark ? "#0f172a" : "#ffffff", stroke: isDark ? "#c084fc" : "#7e22ce", "stroke-width": 2.3 }, rotG);
      }

      el("path", {
        d: railcarPath(L, W, 0),
        fill: tr.line_color, stroke: "#ffffff", "stroke-width": 1.35,
        filter: "url(#capsule-shadow)",
      }, rotG);

      const winW = (showTimer ? 4.2 : 3.8) * scaleBoost;
      const winH = Math.max(2.6, W - 3.6);
      const winPadRight = 1.8 * scaleBoost;
      el("rect", {
        x: (L / 2) - winW - winPadRight, y: -winH / 2, width: winW, height: winH,
        rx: Math.min(1.3, winW * 0.34),
        fill: tr.age_color, stroke: "#ffffff", "stroke-width": 1.2,
      }, rotG);

      if (showTimer && tr.age_sec >= 0) {
        const label = tr.age_sec < 1000 ? `${tr.age_sec}s` : `${Math.floor(tr.age_sec / 60)}m`;
        const fs = 8.4 * scaleBoost;
        const bodyShift = -(winW + winPadRight) * 0.48;
        g.setAttribute("data-tshift", bodyShift.toFixed(2));
        g.setAttribute("data-tfs", fs.toFixed(1));
        const tt = el("text", {
          x: (cx + cosR * bodyShift).toFixed(2),
          y: (cy + sinR * bodyShift + fs * 0.34).toFixed(2),
          "text-anchor": "middle", "font-size": fs.toFixed(1), "font-weight": 800,
          "font-family": "Inter,Segoe UI,sans-serif",
          fill: tr.text_color, "pointer-events": "none",
        }, g);
        tt.textContent = label;
      }
    }
    gT.appendChild(frag);
  }

  function selectTrainByKey(key) {
    const tr = trainByKey.get(key);
    if (!tr) return;
    selectedTrainKey = tr.key;
    selectedStationId = null;
    renderSelectedStationRings();
    renderTrains();
    updateDetailCard();
    renderTable();
    showTrainCallout(tr);
  }

  // ---------------------------------------------------------------------------
  // 60fps Smooth Interpolation Loop
  // ---------------------------------------------------------------------------
  const shortestAngleDelta = (a, b) => ((b - a + 540) % 360) - 180;

  function syncAnimTargets(snapNow = false) {
    if (!STATE) return;
    const now = performance.now();
    const measured = lastSmoothTick > 0 ? Math.max(38, Math.min(180, now - lastSmoothTick)) : 60;
    lastSmoothTick = now;
    const dur = (STATE.smooth_mode && !snapNow) ? measured * 1.15 : 1;
    const nextKeys = new Set();
    for (const tr of STATE.trains) {
      nextKeys.add(tr.key);
      const prev = animMap.get(tr.key);
      if (!prev || snapNow || !STATE.smooth_mode || Math.hypot(tr.x - prev.x, tr.y - prev.y) > 75) {
        animMap.set(tr.key, {
          px: tr.x, py: tr.y, phdg: tr.heading,
          tx: tr.x, ty: tr.y, thdg: tr.heading,
          x: tr.x, y: tr.y, hdg: tr.heading,
          t0: now, dur: 1,
        });
      } else {
        prev.px = prev.x; prev.py = prev.y; prev.phdg = prev.hdg;
        prev.tx = tr.x; prev.ty = tr.y; prev.thdg = tr.heading;
        prev.t0 = now; prev.dur = dur;
      }
    }
    for (const k of animMap.keys()) {
      if (!nextKeys.has(k)) animMap.delete(k);
    }
    ensureAnimLoop();
  }

  function applyAnimPositionsToDom() {
    if (!STATE || !SCENE || !STATE.smooth_mode) return;
    const now = performance.now();
    const activeCalloutKey = hoveredTrainKey || selectedTrainKey;
    const groups = $("layer-trains").children;
    for (let i = 0; i < groups.length; i++) {
      const g = groups[i];
      const key = g.getAttribute("data-key");
      const a = animMap.get(key);
      if (!a) continue;
      const u = Math.min(1, (now - a.t0) / Math.max(1, a.dur));
      a.x = a.px + (a.tx - a.px) * u;
      a.y = a.py + (a.ty - a.py) * u;
      a.hdg = a.phdg + shortestAngleDelta(a.phdg, a.thdg) * u;
      const cx = a.x + Number(g.getAttribute("data-ox") || 0);
      const cy = a.y + Number(g.getAttribute("data-oy") || 0);
      const rotG = g.firstElementChild;
      if (rotG) rotG.setAttribute("transform", `translate(${cx.toFixed(2)} ${cy.toFixed(2)}) rotate(${(a.hdg - 90).toFixed(1)})`);
      const txt = g.lastElementChild;
      if (txt && txt.tagName === "text") {
        const shift = Number(g.getAttribute("data-tshift") || 0);
        const fs = Number(g.getAttribute("data-tfs") || 8.4);
        const rad = ((a.hdg - 90) * Math.PI) / 180;
        txt.setAttribute("x", (cx + Math.cos(rad) * shift).toFixed(2));
        txt.setAttribute("y", (cy + Math.sin(rad) * shift + fs * 0.34).toFixed(2));
      }
      if (key === activeCalloutKey && calloutState && calloutState.targetId === `train:${key}`) {
        calloutState.sx = cx;
        calloutState.sy = cy;
        const [bx0, by0, bx1, by1] = calloutState.box;
        drawCalloutLeader(cx, cy, bx0, by0, bx1 - bx0, by1 - by0, calloutState.accent);
      }
    }
  }

  function ensureAnimLoop() {
    if (rafId !== null || !STATE || !STATE.smooth_mode) return;
    const step = () => {
      if (!STATE || !STATE.smooth_mode || drag) { rafId = null; return; }
      applyAnimPositionsToDom();
      rafId = requestAnimationFrame(step);
    };
    rafId = requestAnimationFrame(step);
  }

  // ---------------------------------------------------------------------------
  // Stationary, Same-Color-Avoiding Callout Placement
  // ---------------------------------------------------------------------------
  function segmentIntersectsRect(x1, y1, x2, y2, rx0, ry0, rx1, ry1, pad) {
    const ax0 = rx0 - pad, ay0 = ry0 - pad, ax1 = rx1 + pad, ay1 = ry1 + pad;
    if (Math.max(x1, x2) < ax0 || Math.min(x1, x2) > ax1 || Math.max(y1, y2) < ay0 || Math.min(y1, y2) > ay1) return false;
    const dx = x2 - x1, dy = y2 - y1;
    let t0 = 0, t1 = 1;
    const tests = [[-dx, x1 - ax0], [dx, ax1 - x1], [-dy, y1 - ay0], [dy, ay1 - y1]];
    for (let i = 0; i < 4; i++) {
      const p = tests[i][0], q = tests[i][1];
      if (Math.abs(p) < 1e-9) { if (q < 0) return false; }
      else {
        const r = q / p;
        if (p < 0) { if (r > t1) return false; if (r > t0) t0 = r; }
        else { if (r < t0) return false; if (r < t1) t1 = r; }
      }
    }
    return t0 <= t1;
  }

  function chooseClearBox(anchorX, anchorY, boxW, boxH, targetRoutes = [], startGap = 20) {
    const stage = $("map-stage").getBoundingClientRect();
    const drawerEl = $("drawer");
    const minX = 128;
    const maxRight = drawerEl.classList.contains("collapsed")
      ? stage.width - 14
      : (drawerEl.getBoundingClientRect().left - stage.left - 12);
    const minY = 68;
    const maxBottom = stage.height - 60;
    const maxX0 = Math.max(minX, maxRight - boxW);
    const maxY0 = Math.max(minY, maxBottom - boxH);

    const routeSet = new Set(targetRoutes || []);
    const sameTrainBoxes = [];
    const otherTrainBoxes = [];
    const anchorBox = [anchorX - 16, anchorY - 16, anchorX + 16, anchorY + 16];

    if (STATE && SCENE) {
      const lw = SCENE.line_width || 4;
      const trPadX = (SCENE.zoom >= NET.thresholds.counter_min_zoom ? Math.max(29, lw * 5.2) : Math.max(17, lw * 4.4)) * 0.52 + 5;
      const trPadY = trPadX * 0.85;
      for (const t of STATE.trains) {
        if (!visibleLines.has(t.route)) continue;
        const tb = [t.x - trPadX, t.y - trPadY, t.x + trPadX, t.y + trPadY];
        (routeSet.has(t.route) ? sameTrainBoxes : otherTrainBoxes).push(tb);
      }
    }

    const sameTrackSegs = [];
    const otherTrackSegs = [];
    for (let i = 0; i < sceneTrackSegs.length; i++) {
      const sg = sceneTrackSegs[i];
      if (sg[7] < minX - 20 || sg[5] > maxRight + 20 || sg[8] < minY - 20 || sg[6] > maxBottom + 20) continue;
      (routeSet.has(sg[0]) ? sameTrackSegs : otherTrackSegs).push(sg);
    }

    const trackPad = SCENE ? Math.max(5, SCENE.line_width * 0.8 + 3) : 6;

    const scoreBox = (bx0, by0) => {
      const bx1 = bx0 + boxW, by1 = by0 + boxH;
      let pen = 0;
      let clearSame = true;
      if (bx0 < anchorBox[2] && bx1 > anchorBox[0] && by0 < anchorBox[3] && by1 > anchorBox[1]) {
        pen += 5000; clearSame = false;
      }
      for (let i = 0; i < sameTrainBoxes.length; i++) {
        const tb = sameTrainBoxes[i];
        if (bx0 < tb[2] && bx1 > tb[0] && by0 < tb[3] && by1 > tb[1]) {
          const area = (Math.min(bx1, tb[2]) - Math.max(bx0, tb[0])) * (Math.min(by1, tb[3]) - Math.max(by0, tb[1]));
          pen += area * 2.5 + 3200; clearSame = false;
        }
      }
      for (let i = 0; i < sameTrackSegs.length; i++) {
        const sg = sameTrackSegs[i];
        if (bx1 < sg[5] - trackPad || bx0 > sg[7] + trackPad || by1 < sg[6] - trackPad || by0 > sg[8] + trackPad) continue;
        if (segmentIntersectsRect(sg[1], sg[2], sg[3], sg[4], bx0, by0, bx1, by1, trackPad)) {
          pen += 1400; clearSame = false;
        }
      }
      for (let i = 0; i < otherTrainBoxes.length; i++) {
        const tb = otherTrainBoxes[i];
        if (bx0 < tb[2] && bx1 > tb[0] && by0 < tb[3] && by1 > tb[1]) pen += 28;
      }
      for (let i = 0; i < otherTrackSegs.length; i++) {
        const sg = otherTrackSegs[i];
        if (bx1 < sg[5] - 2 || bx0 > sg[7] + 2 || by1 < sg[6] - 2 || by0 > sg[8] + 2) continue;
        if (segmentIntersectsRect(sg[1], sg[2], sg[3], sg[4], bx0, by0, bx1, by1, 2)) pen += 6;
      }
      return { pen, clear: clearSame };
    };

    const seen = new Set();
    let best = {
      x: Math.max(minX, Math.min(maxX0, anchorX + startGap)),
      y: Math.max(minY, Math.min(maxY0, anchorY - boxH * 0.5)),
      score: Infinity, clear: false,
    };

    const consider = (bx0, by0) => {
      const key = `${Math.round(bx0 * 0.5)}_${Math.round(by0 * 0.5)}`;
      if (seen.has(key)) return;
      seen.add(key);
      const { pen, clear } = scoreBox(bx0, by0);
      const cx = Math.max(bx0, Math.min(bx0 + boxW, anchorX));
      const cy = Math.max(by0, Math.min(by0 + boxH, anchorY));
      const total = pen + Math.hypot(cx - anchorX, cy - anchorY) * 2.2;
      if (total < best.score) best = { x: bx0, y: by0, score: total, clear };
    };

    for (const gap of CALLOUT_GAPS) {
      if (gap < startGap) continue;
      for (let d = 0; d < CALLOUT_DIRS.length; d++) {
        const [ux, uy] = CALLOUT_DIRS[d];
        let bx0 = ux > 0.25 ? anchorX + gap * ux : (ux < -0.25 ? anchorX + gap * ux - boxW : anchorX - boxW * 0.5);
        let by0 = uy > 0.25 ? anchorY + gap * uy : (uy < -0.25 ? anchorY + gap * uy - boxH : anchorY - boxH * 0.5);
        consider(Math.max(minX, Math.min(maxX0, bx0)), Math.max(minY, Math.min(maxY0, by0)));
      }
      if (best.clear && gap >= 74) return best;
    }

    const rMinX = Math.max(minX, anchorX - boxW - 180), rMaxX = Math.min(maxX0, anchorX + 180);
    const rMinY = Math.max(minY, anchorY - boxH - 180), rMaxY = Math.min(maxY0, anchorY + 180);
    for (let x = rMinX; x <= rMaxX; x += 22) {
      for (let y = rMinY; y <= rMaxY; y += 22) consider(x, y);
    }
    return best;
  }

  function drawCalloutLeader(sx, sy, bx, by, bw, bh, accent) {
    const gL = $("layer-callout-leader");
    gL.innerHTML = "";
    const tx = Math.max(bx, Math.min(bx + bw, sx));
    const ty = Math.max(by, Math.min(by + bh, sy));
    if (Math.hypot(tx - sx, ty - sy) < 12) return;
    el("line", { x1: sx, y1: sy, x2: tx, y2: ty, stroke: isDark ? "#0b1220" : "#ffffff", "stroke-width": 3.0, "stroke-linecap": "round", opacity: 0.9 }, gL);
    el("line", { x1: sx, y1: sy, x2: tx, y2: ty, stroke: accent || "#64748b", "stroke-width": 1.4, "stroke-dasharray": "3,2.5", "stroke-linecap": "round" }, gL);
  }

  function isBoxStillValid(box, sx, sy, targetRoutes) {
    const [bx0, by0, bx1, by1] = box;
    const stage = $("map-stage").getBoundingClientRect();
    const drawerEl = $("drawer");
    const maxRight = drawerEl.classList.contains("collapsed")
      ? stage.width - 14
      : (drawerEl.getBoundingClientRect().left - stage.left - 12);
    if (bx0 < 128 || bx1 > maxRight || by0 < 68 || by1 > stage.height - 60) return false;

    const edgeDist = Math.hypot(Math.max(bx0, Math.min(bx1, sx)) - sx, Math.max(by0, Math.min(by1, sy)) - sy);
    if (edgeDist < 10 || edgeDist > 185) return false;

    const routeSet = new Set(targetRoutes || []);
    if (STATE && SCENE) {
      for (const t of STATE.trains) {
        if (!visibleLines.has(t.route) || !routeSet.has(t.route)) continue;
        if (t.x + 20 > bx0 && t.x - 20 < bx1 && t.y + 16 > by0 && t.y - 16 < by1) return false;
      }
      const trackPad = Math.max(5, SCENE.line_width * 0.8 + 3);
      for (let i = 0; i < sceneTrackSegs.length; i++) {
        const sg = sceneTrackSegs[i];
        if (!routeSet.has(sg[0])) continue;
        if (bx1 < sg[5] - trackPad || bx0 > sg[7] + trackPad || by1 < sg[6] - trackPad || by0 > sg[8] + trackPad) continue;
        if (segmentIntersectsRect(sg[1], sg[2], sg[3], sg[4], bx0, by0, bx1, by1, trackPad)) return false;
      }
    }
    return true;
  }

  function positionCallout(sx, sy, targetRoutes = [], accent = "#64748b", targetId = "") {
    callout.classList.remove("hidden");
    const cw = callout.offsetWidth || 256;
    const ch = callout.offsetHeight || 130;

    if (calloutState && targetId && calloutState.targetId === targetId && isBoxStillValid(calloutState.box, sx, sy, targetRoutes)) {
      const [bx0, by0] = calloutState.box;
      calloutState.sx = sx;
      calloutState.sy = sy;
      calloutState.box = [bx0, by0, bx0 + cw, by0 + ch];
      drawCalloutLeader(sx, sy, bx0, by0, cw, ch, accent);
      return;
    }

    const placed = chooseClearBox(sx, sy, cw, ch, targetRoutes, 22);
    callout.style.left = `${placed.x.toFixed(1)}px`;
    callout.style.top = `${placed.y.toFixed(1)}px`;
    drawCalloutLeader(sx, sy, placed.x, placed.y, cw, ch, accent);
    calloutState = { targetId, sx, sy, routes: targetRoutes, accent, box: [placed.x, placed.y, placed.x + cw, placed.y + ch] };
  }

  function hideCallout() {
    callout.classList.add("hidden");
    $("layer-callout-leader").innerHTML = "";
    calloutState = null;
  }

  function checkCalloutAgainstMovingTrains() {
    if (!calloutState || callout.classList.contains("hidden") || !STATE) return;
    let sx = calloutState.sx, sy = calloutState.sy;
    if (selectedStationId) {
      const st = stationById.get(selectedStationId);
      if (st) {
        const moved = Math.hypot(st.x - sx, st.y - sy) > 2;
        sx = st.x; sy = st.y;
        if (moved) {
          positionCallout(sx, sy, calloutState.routes, calloutState.accent, `station:${selectedStationId}`);
          return;
        }
      }
    }
    if (!isBoxStillValid(calloutState.box, sx, sy, calloutState.routes)) {
      positionCallout(sx, sy, calloutState.routes, calloutState.accent, "");
    }
  }

  function showTrainCallout(tr) {
    const anim = (STATE && STATE.smooth_mode && animMap.get(tr.key)) || null;
    const ax = anim ? anim.x : tr.x;
    const ay = anim ? anim.y : tr.y;
    const etaTime = tr.eta_label.split(" (")[0];
    const smText = tr.smooth
      ? (tr.smooth.holding_name ? `Hold · ${tr.smooth.holding_name}` : `${tr.smooth.speed_mph.toFixed(1)} mph · ${tr.smooth.phase}`)
      : "";
    const sm = tr.smooth
      ? `<div class="callout-meta muted">Smooth: ${escHtml(smText)} (${escHtml(tr.smooth.offset)})</div>`
      : "";
    callout.style.borderColor = tr.line_color;
    callout.innerHTML = `
      <div class="callout-head">
        <span class="line-pill" style="background:${tr.line_color};color:${tr.text_color}">${escHtml(tr.line_short)}</span>
        <span>Train #${escHtml(tr.run)}</span>
        ${tr.is_delayed ? `<span class="eta-chip delayed">Delayed</span>` : ""}
      </div>
      <div class="callout-line"><b>Dir:</b> ${escHtml(tr.dir_label)}</div>
      <div class="callout-line"><b>Nearest:</b> ${escHtml(tr.nearest_name)} (${tr.nearest_mi.toFixed(2)} mi)</div>
      <div class="callout-line"><b>Next:</b> ${escHtml(tr.next_name)}</div>
      <div class="callout-line"><b>ETA:</b> <span class="mono">${escHtml(compactEta(tr))}</span> <span class="muted">(${escHtml(etaTime)})</span></div>
      <div class="callout-meta muted">Moved: ${escHtml(tr.moved_label)} · prdt ${escHtml(tr.prdt_label)}</div>
      ${sm}
    `;
    positionCallout(ax, ay, [tr.route], tr.line_color, `train:${tr.key}`);
  }

  async function onStationClick(sid) {
    selectedTrainKey = null;
    hoveredTrainKey = null;
    if (labelMode === "Off") {
      if (pinnedStations.has(sid)) pinnedStations.delete(sid);
      else pinnedStations.add(sid);
      $("btn-clear-pins").disabled = pinnedStations.size === 0;
      renderScene();
    }
    if (selectedStationId === sid) {
      selectedStationId = null;
      hideCallout();
      renderSelectedStationRings();
      return;
    }
    selectedStationId = sid;
    renderSelectedStationRings();
    const s = stationById.get(sid);
    if (!s) return;
    const res = await fetch(`/api/station/${encodeURIComponent(sid)}`);
    if (!res.ok) return;
    const data = await res.json();
    const primaryCol = data.lines[0] ? data.lines[0].color : "#0f172a";
    callout.style.borderColor = primaryCol;
    const badges = data.lines
      .map((l) => `<span class="line-pill" style="background:${l.color};color:${l.text_color}">${escHtml(l.short)}</span>`)
      .join(" ");
    const dirs = data.directions.map((d) => {
      const rows = d.trains.length
        ? d.trains.map((t) => `<div class="callout-row"><span><b style="color:${t.line_color}">●</b> ${escHtml(t.line_short)} #${escHtml(t.run)} → ${escHtml(t.dest)}</span><span class="eta-chip ${t.is_delayed ? "delayed" : (t.is_due ? "due" : "")}">${escHtml(t.eta)}</span></div>`).join("")
        : `<div class="muted" style="font-size:9.5px">No approaching trains</div>`;
      return `<div class="callout-dir">▸ ${escHtml(d.dir)}</div>${rows}`;
    }).join("");
    callout.innerHTML = `<div class="callout-head">${escHtml(data.name)} ${badges}</div>${dirs}`;
    positionCallout(s.x, s.y, data.lines.map((l) => l.code), primaryCol, `station:${sid}`);
  }

  // ---------------------------------------------------------------------------
  // Docks, Table & Modals
  // ---------------------------------------------------------------------------
  function renderDock() {
    if (!STATE) return;
    const mb = $("mode-badge");
    const dot = $("status-dot");
    mb.textContent = STATE.simulation_mode ? "SIM" : "LIVE";
    mb.className = `mode-text ${STATE.simulation_mode ? "sim" : "live"}`;
    $("btn-live").classList.toggle("active", !STATE.simulation_mode);
    $("btn-sim").classList.toggle("active", STATE.simulation_mode);
    dot.className = `status-dot${STATE.status_is_error ? " err" : (STATE.simulation_mode ? " sim" : "")}`;
    dot.title = STATE.status_message;

    const pauseIco = $("pause-ico");
    if (STATE.polling_active) {
      $("btn-pause").title = "Pause polling";
      pauseIco.innerHTML = `<rect x="4.5" y="3.2" width="2.4" height="9.6" rx="0.8" fill="currentColor"/><rect x="9.1" y="3.2" width="2.4" height="9.6" rx="0.8" fill="currentColor"/>`;
    } else {
      $("btn-pause").title = "Resume polling";
      pauseIco.innerHTML = `<polygon points="5,3 13,8 5,13" fill="currentColor"/>`;
    }

    $("poll-slider").value = STATE.poll_interval;
    $("poll-value").textContent = `${STATE.poll_interval}s`;

    const rl = STATE.rate_limit;
    const frac = Math.max(0.05, Math.min(1, rl.tx_1m / Math.max(1, rl.max_1m)));
    const arc = $("rate-arc");
    arc.setAttribute("stroke-dashoffset", (22 * (1 - frac)).toFixed(2));
    arc.setAttribute("stroke", frac >= 0.9 ? "#ef4444" : (frac >= 0.65 ? "#f59e0b" : "#22c55e"));
    $("telemetry-text").textContent = `${rl.tx_1m}/${rl.max_1m} · ${formatDayQuota(rl.tx_day)}/${formatDayQuota(rl.max_day)}`;
    $("quota-wrap").title = `${STATE.status_message} · Next poll: ${STATE.polling_active ? `${rl.next_poll_s}s` : "PAUSED"}`;

    const toast = $("status-toast");
    if (STATE.status_is_error) { toast.textContent = STATE.status_message; toast.classList.remove("hidden"); }
    else { toast.classList.add("hidden"); }

    $("btn-smooth").className = `rail-btn${STATE.smooth_mode ? " active-smooth" : ""}`;
    $("btn-bunching").className = `rail-btn${STATE.show_bunching ? " active-bunch" : ""}`;

    const k = STATE.kpis;
    $("log-count").textContent = (k.edge_events || k.pair_events) ? `${k.edge_events}E·${k.pair_events}P` : "0";
    $("kpi-active").textContent = k.active;
    $("kpi-due").textContent = k.due;
    $("kpi-bunch").textContent = k.bunching;
    $("kpi-delay").textContent = k.delayed;
    $("active-count-pill").textContent = k.active;
    $("restore-count").textContent = k.active;
    $("kpi-bunch-card").classList.toggle("alert-bunch", k.bunching > 0);
    $("kpi-delay-card").classList.toggle("alert-delay", k.delayed > 0);
  }

  function renderTable() {
    if (!STATE || $("drawer").classList.contains("collapsed")) return;
    const q = $("search-input").value.trim().toLowerCase();
    const rows = STATE.trains.filter((t) => {
      if (!visibleLines.has(t.route)) return false;
      if (!q) return true;
      return `${t.run} ${t.line_name} ${t.dir_label} ${t.nearest_name} ${t.next_name}`.toLowerCase().includes(q);
    });
    const dir = sortAsc ? 1 : -1;
    rows.sort((a, b) => {
      if (sortCol === "run") return (parseInt(a.run, 10) - parseInt(b.run, 10)) * dir;
      if (sortCol === "line") return (a.line_name.localeCompare(b.line_name) || a.run.localeCompare(b.run)) * dir;
      if (sortCol === "dir") return a.dir_label.localeCompare(b.dir_label) * dir;
      if (sortCol === "nearest") return a.nearest_name.localeCompare(b.nearest_name) * dir;
      if (sortCol === "next") return a.next_name.localeCompare(b.next_name) * dir;
      if (sortCol === "eta") return (a.eta_sec - b.eta_sec) * dir;
      if (sortCol === "age") return (a.age_sec - b.age_sec) * dir;
      return 0;
    });

    $("trains-tbody").innerHTML = rows.map((t) => {
      const ink = lineTextInk(t.route, t.line_color);
      const etaTime = t.eta_label.split(" (")[0];
      const chipCls = t.is_delayed ? "delayed" : (t.is_due ? "due" : "");
      return `
        <tr data-key="${escHtml(t.key)}" class="${t.key === selectedTrainKey ? "selected" : ""}">
          <td class="run-cell" style="--line-col:${t.line_color};--line-ink:${ink}">${escHtml(t.run)}</td>
          <td class="line-cell" style="--line-ink:${ink}">${escHtml(t.line_short)}</td>
          <td>${escHtml(t.dir_label)}</td>
          <td>${escHtml(t.nearest_name)}</td>
          <td>${escHtml(t.next_name)}</td>
          <td class="eta-cell"><span class="eta-time">${escHtml(etaTime)}</span><span class="eta-chip ${chipCls}">${escHtml(compactEta(t))}</span></td>
          <td class="age-cell age-${t.tag}">${escHtml(formatCompactAge(t.age_label))}</td>
        </tr>
      `;
    }).join("");
  }

  function updateDetailCard() {
    if ($("drawer").classList.contains("collapsed")) return;
    const body = $("detail-body");
    if (!selectedTrainKey || !STATE) {
      body.textContent = "Click any train marker on the map or row above to inspect.";
      return;
    }
    const t = trainByKey.get(selectedTrainKey);
    if (!t) {
      body.textContent = "Selected train is no longer active.";
      return;
    }
    const etaTime = t.eta_label.split(" (")[0];
    const sm = t.smooth
      ? `\nSmooth Mode: ${t.smooth.holding_name ? `Holding at ${t.smooth.holding_name}` : `${t.smooth.speed_mph.toFixed(1)} mph (${t.smooth.phase})`} · Δ ${t.smooth.offset}`
      : "";
    body.textContent = `Run #${t.run}  ·  ${t.line_name}  ·  ${t.dir_label} (${t.heading_raw}°)\nNearest: ${t.nearest_name} (${t.nearest_mi.toFixed(2)} mi)  ·  Next: ${t.next_name}\nETA: ${compactEta(t)} (${etaTime})  ·  Last Moved: ${t.moved_label}\nPrediction (prdt): ${t.prdt_label} (${t.prdt_age})  ·  Feed (tmst): ${STATE.api_ts}${sm}`;
  }

  function renderBunchModal() {
    if (!STATE) return;
    $("bunch-edges-list").innerHTML = STATE.bunching_log.edges.length
      ? STATE.bunching_log.edges.map((e) => `<div class="modal-row" data-route="${escHtml(e.route)}" data-from="${escHtml(e.from)}" data-to="${escHtml(e.to)}"><span><b>${escHtml(e.label)}</b></span><span><span class="modal-badge ${e.active ? "active" : "cleared"}">${e.active ? "ACTIVE" : "Cleared"}</span> ×${e.count}</span></div>`).join("")
      : `<div class="empty-note">No bunching events recorded yet.</div>`;
    $("bunch-pairs-list").innerHTML = STATE.bunching_log.pairs.length
      ? STATE.bunching_log.pairs.map((p) => `<div class="modal-row" data-fwd="${escHtml(p.fwd)}"><span>${escHtml(p.label)}</span><span class="mono"><b>×${p.count}</b></span></div>`).join("")
      : `<div class="empty-note">No bunched train pairs recorded yet.</div>`;
  }

  function syncLineChips() {
    for (const b of document.querySelectorAll(".line-chip")) {
      b.classList.toggle("off", !visibleLines.has(b.getAttribute("data-code")));
    }
  }

  function buildLineChips() {
    const host = $("line-chips");
    host.innerHTML = "";
    for (const code of NET.route_order) {
      const l = NET.lines[code];
      visibleLines.add(code);
      const b = document.createElement("button");
      b.className = "line-chip";
      b.setAttribute("data-code", code);
      b.style.background = l.color;
      b.style.color = l.text_color;
      b.title = l.name;
      b.textContent = LINE_SHORT_BADGE[code] || l.short;
      b.addEventListener("click", () => {
        if (visibleLines.has(code)) visibleLines.delete(code);
        else visibleLines.add(code);
        syncLineChips();
        refreshScene(true);
      });
      host.appendChild(b);
    }
  }

  // ---------------------------------------------------------------------------
  // Server Sync & Controls
  // ---------------------------------------------------------------------------
  async function postControl(action, value = null) {
    const url = NET ? `/api/control?${viewQueryString(false)}` : "/api/control";
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, value }),
    });
    if (res.ok) {
      const next = await res.json();
      ingestState(next, action === "toggle_smooth" || action === "toggle_mode");
      renderAll();
      schedulePoll();
    }
  }

  function renderAll() {
    renderDock();
    renderBunching();
    renderSelectedStationRings();
    renderTrains();
    renderTable();
    updateDetailCard();
    if (!$("bunch-modal").classList.contains("hidden")) renderBunchModal();
    if (hoveredTrainKey) {
      const h = trainByKey.get(hoveredTrainKey);
      if (h) showTrainCallout(h);
    } else if (selectedTrainKey) {
      const s = trainByKey.get(selectedTrainKey);
      if (s) showTrainCallout(s);
    } else if (selectedStationId) {
      checkCalloutAgainstMovingTrains();
    }
  }

  async function fetchState() {
    if (drag || (performance.now() - activeWheelAt) < 220) {
      schedulePoll();
      return;
    }
    const mySeq = ++stateSeq;
    const reqSceneSeq = sceneSeq;
    try {
      const res = await fetch(`/api/state?${viewQueryString(false)}`, { cache: "no-store" });
      if (res.ok && mySeq === stateSeq && reqSceneSeq === sceneSeq && !drag) {
        ingestState(await res.json(), false);
        renderAll();
      }
    } catch (_) {
      $("status-dot").className = "status-dot err";
      const toast = $("status-toast");
      toast.textContent = "Server disconnected";
      toast.classList.remove("hidden");
    }
    schedulePoll();
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(fetchState, (STATE && STATE.smooth_mode) ? 55 : 800);
  }

  // ---------------------------------------------------------------------------
  // Event Binding (with Event Delegation on Dynamic Layers & Tables)
  // ---------------------------------------------------------------------------
  function bindEvents() {
    $("btn-live").addEventListener("click", () => { if (STATE && STATE.simulation_mode) postControl("toggle_mode"); });
    $("btn-sim").addEventListener("click", () => { if (STATE && !STATE.simulation_mode) postControl("toggle_mode"); });
    $("btn-refresh").addEventListener("click", () => postControl("refresh"));
    $("btn-theme").addEventListener("click", () => applyTheme(!isDark));
    $("btn-pause").addEventListener("click", () => postControl("toggle_polling"));
    $("poll-slider").addEventListener("input", (e) => { $("poll-value").textContent = `${e.target.value}s`; });
    $("poll-slider").addEventListener("change", (e) => postControl("set_poll_interval", Number(e.target.value)));
    $("btn-smooth").addEventListener("click", () => postControl("toggle_smooth"));
    $("btn-bunching").addEventListener("click", () => postControl("toggle_bunching"));
    $("btn-log").addEventListener("click", () => { renderBunchModal(); $("bunch-modal").classList.remove("hidden"); });
    $("btn-close-bunch").addEventListener("click", () => $("bunch-modal").classList.add("hidden"));
    $("btn-reset-bunch").addEventListener("click", () => postControl("reset_bunching_counts"));
    $("btn-lines-all").addEventListener("click", () => { NET.route_order.forEach((c) => visibleLines.add(c)); syncLineChips(); refreshScene(true); });
    $("btn-lines-none").addEventListener("click", () => { visibleLines.clear(); syncLineChips(); refreshScene(true); });
    $("btn-labels").addEventListener("click", () => {
      labelMode = LABEL_MODES[(LABEL_MODES.indexOf(labelMode) + 1) % LABEL_MODES.length];
      $("btn-labels").textContent = `Labels: ${labelMode}`;
      refreshScene(true);
    });
    $("btn-clear-pins").addEventListener("click", () => { pinnedStations.clear(); $("btn-clear-pins").disabled = true; refreshScene(true); });

    $("btn-zoom-in").addEventListener("click", () => {
      const { w, h } = stageSize();
      const { openCx, openCy } = openCanvasMetrics(w, h);
      zoomAtPoint(openCx, openCy, cam.zoom * 1.28);
    });
    $("btn-zoom-out").addEventListener("click", () => {
      const { w, h } = stageSize();
      const { openCx, openCy } = openCanvasMetrics(w, h);
      zoomAtPoint(openCx, openCy, cam.zoom / 1.28);
    });
    $("btn-loop").addEventListener("click", () => { setLoopCam(); refreshScene(true); });
    $("btn-fit").addEventListener("click", () => { setDefaultCam(); refreshScene(true); });
    $("search-input").addEventListener("input", renderTable);
    $("btn-reset-cols").addEventListener("click", () => {
      $("search-input").value = "";
      sortCol = "line"; sortAsc = true;
      for (const h of document.querySelectorAll("#trains-table thead th")) {
        h.classList.remove("sorted-asc", "sorted-desc");
        if (h.getAttribute("data-col") === "line") h.classList.add("sorted-asc");
      }
      renderTable();
    });

    const setDrawerHidden = (hide) => {
      $("drawer").classList.toggle("collapsed", hide);
      $("btn-toggle-drawer").classList.toggle("hidden", !hide);
      if (NET) {
        if (cam.zoom <= 1.05) setDefaultCam();
        else clampCamera();
        refreshScene(true);
      }
    };
    $("btn-hide-drawer").addEventListener("click", () => setDrawerHidden(true));
    $("btn-toggle-drawer").addEventListener("click", () => setDrawerHidden(false));

    for (const th of document.querySelectorAll("#trains-table thead th")) {
      th.addEventListener("click", () => {
        const col = th.getAttribute("data-col");
        sortAsc = sortCol === col ? !sortAsc : true;
        sortCol = col;
        for (const h of document.querySelectorAll("#trains-table thead th")) {
          h.classList.remove("sorted-asc", "sorted-desc");
        }
        th.classList.add(sortAsc ? "sorted-asc" : "sorted-desc");
        renderTable();
      });
    }

    // Delegated table row selection
    $("trains-tbody").addEventListener("click", async (e) => {
      const trEl = e.target.closest("tr[data-key]");
      if (!trEl) return;
      const key = trEl.getAttribute("data-key");
      const t = trainByKey.get(key);
      if (!t) return;
      selectedTrainKey = key;
      selectedStationId = null;
      const { w, h } = stageSize();
      cam.zoom = clampZoom(Math.max(cam.zoom, 3.0));
      cam.lat = t.lat;
      cam.lon = shiftedCenterLon(t.lon, w, h, cam.zoom);
      await refreshScene(true);
      const updated = trainByKey.get(key);
      if (updated) showTrainCallout(updated);
    });

    // Delegated Bunching modal row jumps
    $("bunch-edges-list").addEventListener("click", async (e) => {
      const r = e.target.closest(".modal-row[data-route]");
      if (!r || !STATE) return;
      visibleLines.add(r.getAttribute("data-route"));
      syncLineChips();
      const edge = STATE.bunched_edges.find((x) => x.from === r.getAttribute("data-from") && x.to === r.getAttribute("data-to"));
      if (edge && edge.points.length >= 2 && SCENE) {
        const mx = (edge.points[0][0] + edge.points[edge.points.length - 1][0]) * 0.5;
        const my = (edge.points[0][1] + edge.points[edge.points.length - 1][1]) * 0.5;
        const { w, h } = stageSize();
        const lat = SCENE.lat - (my - SCENE.h * 0.5) / SCENE.scale_lat;
        const lon = SCENE.lon + (mx - SCENE.w * 0.5) / SCENE.scale_lon;
        cam.zoom = clampZoom(Math.max(cam.zoom, 5.0));
        cam.lat = lat;
        cam.lon = shiftedCenterLon(lon, w, h, cam.zoom);
      }
      $("bunch-modal").classList.add("hidden");
      await refreshScene(true);
    });
    $("bunch-pairs-list").addEventListener("click", async (e) => {
      const r = e.target.closest(".modal-row[data-fwd]");
      if (!r) return;
      const t = trainByKey.get(r.getAttribute("data-fwd"));
      if (t) {
        visibleLines.add(t.route); syncLineChips();
        selectedTrainKey = t.key;
        const { w, h } = stageSize();
        cam.zoom = clampZoom(Math.max(cam.zoom, 5.0));
        cam.lat = t.lat;
        cam.lon = shiftedCenterLon(t.lon, w, h, cam.zoom);
        await refreshScene(true);
        const u = trainByKey.get(t.key);
        if (u) showTrainCallout(u);
      }
      $("bunch-modal").classList.add("hidden");
    });

    // Delegated train hover/click (zero per-train listener churn across 18 Hz updates)
    const gTrains = $("layer-trains");
    gTrains.addEventListener("pointerdown", (e) => {
      const tg = e.target.closest(".train-g");
      if (tg) { e.stopPropagation(); selectTrainByKey(tg.getAttribute("data-key")); }
    });
    gTrains.addEventListener("mouseover", (e) => {
      const tg = e.target.closest(".train-g");
      if (!tg) return;
      const key = tg.getAttribute("data-key");
      if (key === hoveredTrainKey) return;
      hoveredTrainKey = key;
      const tr = trainByKey.get(key);
      if (tr) showTrainCallout(tr);
    });
    gTrains.addEventListener("mouseout", (e) => {
      const tg = e.target.closest(".train-g");
      if (!tg) return;
      if (e.relatedTarget && tg.contains(e.relatedTarget)) return;
      if (hoveredTrainKey === tg.getAttribute("data-key")) hoveredTrainKey = null;
      if (selectedTrainKey) {
        const sel = trainByKey.get(selectedTrainKey);
        if (sel) showTrainCallout(sel);
      } else if (!selectedStationId) {
        hideCallout();
      }
    });

    // Delegated station node & label clicks
    const onDelegatedStationClick = (e) => {
      const target = e.target.closest("[data-sid]");
      if (target) { e.stopPropagation(); onStationClick(target.getAttribute("data-sid")); }
    };
    $("layer-stations").addEventListener("click", onDelegatedStationClick);
    $("layer-labels").addEventListener("click", onDelegatedStationClick);

    // Map pan & zoom
    svg.addEventListener("pointerdown", (e) => {
      if (e.target.closest(".train-g") || e.target.closest("[data-sid]")) return;
      drag = { x: e.clientX, y: e.clientY, lat: cam.lat, lon: cam.lon, moved: false };
      svg.classList.add("dragging");
      svg.setPointerCapture(e.pointerId);
    });
    svg.addEventListener("pointermove", (e) => {
      if (!drag && hoveredTrainKey && !e.target.closest(".train-g")) {
        hoveredTrainKey = null;
        if (selectedTrainKey) {
          const sel = trainByKey.get(selectedTrainKey);
          if (sel) showTrainCallout(sel);
        } else if (!selectedStationId) {
          hideCallout();
        }
      }
      if (!drag || !SCENE) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.hypot(dx, dy) > 4) drag.moved = true;
      cam.lon = drag.lon - dx / SCENE.scale_lon;
      cam.lat = drag.lat + dy / SCENE.scale_lat;
      clampCamera();
      applyInstantPreviewTransform();
    });
    svg.addEventListener("pointerup", () => {
      if (drag && !drag.moved) {
        selectedTrainKey = hoveredTrainKey = selectedStationId = null;
        hideCallout();
        renderSelectedStationRings();
        renderTrains();
        updateDetailCard();
        renderTable();
      } else if (drag && drag.moved) {
        refreshScene(true);
      }
      drag = null;
      svg.classList.remove("dragging");
      ensureAnimLoop();
    });
    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      if (!SCENE) return;
      activeWheelAt = performance.now();
      const rect = svg.getBoundingClientRect();
      const dy = e.deltaMode === 1 ? e.deltaY * 16 : (e.deltaMode === 2 ? e.deltaY * 320 : e.deltaY);
      const step = Math.max(-0.24, Math.min(0.24, -dy * 0.0026));
      zoomAtPoint(e.clientX - rect.left, e.clientY - rect.top, cam.zoom * Math.exp(step));
    }, { passive: false });
    window.addEventListener("resize", () => { clampCamera(); refreshScene(false); });
    window.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        selectedTrainKey = hoveredTrainKey = selectedStationId = null;
        hideCallout();
        $("bunch-modal").classList.add("hidden");
        renderSelectedStationRings();
        renderTrains();
        updateDetailCard();
        renderTable();
      }
    });
  }

  async function init() {
    applyTheme(isDark, false);
    const res = await fetch("/api/network");
    NET = await res.json();
    buildLineChips();
    bindEvents();
    setDefaultCam();
    await refreshScene(true);
    schedulePoll();
  }

  init();
})();
