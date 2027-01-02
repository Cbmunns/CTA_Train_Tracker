/* Zero-dependency SVG + Glass UI client matching the original Hybrid 3+5 concept & Type C Mini Railcar Capsules. */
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

  let NET = null;
  let STATE = null;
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

  // Camera state in 1000x1000 SVG world space.
  // Offset cx slightly right so Chicago sits centered in the open left half behind the floating right card.
  const DEFAULT_CAM = { cx: 810, cy: 500, zoom: 1.0 };
  let cam = { ...DEFAULT_CAM };
  let drag = null;

  const svg = $("map-svg");
  const vpGroup = $("viewport");
  const callout = $("callout");

  const lineShortBadge = {
    red: "R", blue: "B", brn: "Br", g: "G", org: "O", p: "P", pink: "Pk", y: "Y",
  };
  // Darker readable ink color for Yellow line text on white table rows
  const lineTextInk = (code, hex) => (code === "y" ? "#a16207" : hex);

  function strokeScale() {
    return Math.max(0.18, 1.0 / Math.pow(cam.zoom, 0.72));
  }

  function compactEta(t) {
    const s = Math.max(0, Math.round(t.eta_sec));
    if (t.eta_sec >= 90000) return t.is_delayed ? "Delayed" : (t.is_approaching ? "Due" : "—");
    let base;
    if (t.is_approaching || s <= 30) base = s <= 0 ? "Due" : `Due ${s}s`;
    else if (s < 60) base = `${s}s`;
    else base = `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
    return t.is_delayed ? `${base} Dly` : base;
  }

  function formatCompactAge(ageTxt) {
    return String(ageTxt || "").replace(/\s*ago$/i, "");
  }

  function formatDayQuota(n) {
    return n >= 1000 ? `${Math.round(n / 1000)}k` : String(n);
  }

  function applyCamera() {
    const tx = 500 - cam.cx * cam.zoom;
    const ty = 500 - cam.cy * cam.zoom;
    vpGroup.setAttribute("transform", `translate(${tx.toFixed(2)} ${ty.toFixed(2)}) scale(${cam.zoom.toFixed(4)})`);
    updateZoomScaledLayers();
    updateLabelVisibility();
    updateLoopArrowVisibility();
    renderBunching();
    renderSelectedStationRings();
    renderTrains();
  }

  function updateZoomScaledLayers() {
    const inv = strokeScale();
    const lw = 4.5 * inv;
    $("layer-geo-labels").style.display = cam.zoom < 2.6 ? "" : "none";

    for (const pl of $("layer-tracks").querySelectorAll("polyline")) {
      const k = pl.getAttribute("data-kind");
      if (k === "halo") pl.setAttribute("stroke-width", (lw + 2.2 * inv).toFixed(2));
      else if (k === "y-in") pl.setAttribute("stroke-width", Math.max(0.6, lw - 1.8 * inv).toFixed(2));
      else pl.setAttribute("stroke-width", lw.toFixed(2));
    }
    for (const elN of $("layer-stations").querySelectorAll("line")) {
      const k = elN.getAttribute("data-kind");
      elN.setAttribute("stroke-width", ((k === "outer" ? 8.0 : 5.2) * inv).toFixed(2));
    }
    for (const elC of $("layer-stations").querySelectorAll("circle")) {
      const isT = elC.getAttribute("data-term") === "1";
      elC.setAttribute("r", ((isT ? 4.4 : 3.0) * inv).toFixed(2));
      elC.setAttribute("stroke-width", ((isT ? 1.8 : 1.3) * inv).toFixed(2));
    }
    for (const lk of $("layer-transfers").querySelectorAll("polyline")) {
      const solid = lk.getAttribute("data-solid") === "1";
      lk.setAttribute("stroke-width", ((solid ? 2.0 : 1.4) * inv).toFixed(2));
    }
    for (const a of $("layer-loop-arrows").querySelectorAll("g")) {
      const base = a.getAttribute("data-base");
      a.setAttribute("transform", `${base} scale(${(inv * 1.12).toFixed(3)})`);
    }
  }

  function worldToScreen(wx, wy) {
    const pt = svg.createSVGPoint();
    pt.x = (wx * cam.zoom) + (500 - cam.cx * cam.zoom);
    pt.y = (wy * cam.zoom) + (500 - cam.cy * cam.zoom);
    const m = svg.getScreenCTM();
    if (!m) return { x: 0, y: 0 };
    const sp = pt.matrixTransform(m);
    const stage = $("map-stage").getBoundingClientRect();
    return { x: sp.x - stage.left, y: sp.y - stage.top };
  }

  function ptsAttr(pts) {
    return pts.map((p) => `${p[0]},${p[1]}`).join(" ");
  }

  function buildStaticMap() {
    // Full-bleed subtle dot-matrix land texture extending well past 0..1000
    const gGrid = $("layer-grid");
    gGrid.innerHTML = "";
    el("rect", { x: -1200, y: -600, width: 3400, height: 2200, fill: "url(#land-dots)" }, gGrid);

    // Lake Michigan extending far east/north/south so full-bleed viewport stays continuous behind floating card
    const gWater = $("layer-water");
    gWater.innerHTML = "";
    const lakePts = NET.lake_polygon.map(([x, y]) => [x, y]);
    // Extend eastern lake boundary far offscreen so no clipped vertical edge shows under the right card
    const maxLakeX = Math.max(...lakePts.map((p) => p[0]));
    const extendedLake = lakePts.map(([x, y]) => {
      if (x >= maxLakeX - 2) return [2200, y];
      if (y <= 15) return [x, -500];
      if (y >= 985) return [x, 1500];
      return [x, y];
    });
    el("polygon", {
      points: ptsAttr(extendedLake),
      fill: "#e6f2f9", stroke: "#c5ddef", "stroke-width": 1.3,
    }, gWater);
    for (const seg of NET.river_lines) {
      el("polyline", {
        points: ptsAttr(seg), fill: "none", stroke: "#d4e8f5",
        "stroke-width": 3.2, "stroke-linecap": "round", "stroke-linejoin": "round",
      }, gWater);
    }

    // Subtle geographic labels
    const gGeo = $("layer-geo-labels");
    gGeo.innerHTML = "";
    for (const g of NET.geo_labels) {
      const t = el("text", {
        x: g.x, y: g.y, "text-anchor": "middle", "font-size": g.size * 1.12,
        class: g.text === "LAKE MICHIGAN" ? "geo-label lake" : "geo-label",
      }, gGeo);
      t.textContent = g.text;
    }

    renderTracksAndStations();
  }

  function renderTracksAndStations() {
    const gTracks = $("layer-tracks");
    const gXfer = $("layer-transfers");
    const gArrows = $("layer-loop-arrows");
    const gSta = $("layer-stations");
    const gLbl = $("layer-labels");
    gTracks.innerHTML = gXfer.innerHTML = gArrows.innerHTML = gSta.innerHTML = gLbl.innerHTML = "";

    const lw = 4.5;
    for (const code of NET.draw_order) {
      if (!visibleLines.has(code)) continue;
      const segs = NET.tracks_svg[code] || [];
      const col = NET.lines[code].color;
      for (const pts of segs) {
        if (pts.length < 2) continue;
        const pa = ptsAttr(pts);
        el("polyline", {
          points: pa, fill: "none", stroke: "#f8fafc", "stroke-width": lw + 2.4,
          "stroke-linecap": "round", "stroke-linejoin": "round", "data-kind": "halo",
        }, gTracks);
        if (code === "y") {
          el("polyline", {
            points: pa, fill: "none", stroke: "#9a7b00", "stroke-width": lw,
            "stroke-linecap": "round", "stroke-linejoin": "round", "data-kind": "main",
          }, gTracks);
          el("polyline", {
            points: pa, fill: "none", stroke: col, "stroke-width": lw - 1.9,
            "stroke-linecap": "round", "stroke-linejoin": "round", "data-kind": "y-in",
          }, gTracks);
        } else {
          el("polyline", {
            points: pa, fill: "none", stroke: col, "stroke-width": lw,
            "stroke-linecap": "round", "stroke-linejoin": "round", "data-kind": "main",
          }, gTracks);
        }
      }
    }

    // One-way Loop chevrons
    for (const a of NET.loop_arrows) {
      if (!visibleLines.has(a.route)) continue;
      const base = `translate(${a.x} ${a.y}) rotate(${a.angle})`;
      const grp = el("g", { transform: base, "data-base": base }, gArrows);
      el("polyline", {
        points: "-2.2,-2.5 2.0,0 -2.2,2.5", fill: "none", stroke: "#ffffff",
        "stroke-width": 1.3, "stroke-linecap": "round", "stroke-linejoin": "round",
      }, grp);
    }

    // Loop Red <-> Blue pedestrian transfer links
    if (visibleLines.has("red") && visibleLines.has("blue")) {
      for (const lk of NET.transfer_links) {
        el("polyline", {
          points: ptsAttr(lk.points), fill: "none",
          stroke: lk.kind === "solid" ? "#0f172a" : "#64748b",
          "stroke-width": lk.kind === "solid" ? 2.0 : 1.5,
          "stroke-dasharray": lk.kind === "dashed" ? "3,3" : "",
          "stroke-linecap": "round", "data-solid": lk.kind === "solid" ? "1" : "0",
        }, gXfer);
      }
    }

    // Station nodes
    for (const s of NET.stations) {
      const vLines = s.lines.filter((c) => visibleLines.has(c));
      if (!vLines.length) continue;
      const nodeG = el("g", { class: "sta-node", "data-sid": s.id }, gSta);
      if (vLines.length >= 2 && s.span >= 2.0) {
        el("line", {
          x1: s.pa[0], y1: s.pa[1], x2: s.pb[0], y2: s.pb[1],
          stroke: "#0f172a", "stroke-width": 8.0, "stroke-linecap": "round", "data-kind": "outer",
        }, nodeG);
        el("line", {
          x1: s.pa[0], y1: s.pa[1], x2: s.pb[0], y2: s.pb[1],
          stroke: "#ffffff", "stroke-width": 5.2, "stroke-linecap": "round", "data-kind": "inner",
        }, nodeG);
      } else {
        const r = s.is_terminal ? 4.4 : 3.0;
        const col = (s.is_terminal || s.is_transfer) ? "#0f172a" : NET.lines[vLines[0]].color;
        el("circle", {
          cx: s.x, cy: s.y, r, fill: "#ffffff", stroke: col,
          "stroke-width": (s.is_terminal || s.is_transfer) ? 1.8 : 1.3,
          "data-term": s.is_terminal ? "1" : "0",
        }, nodeG);
      }
      nodeG.addEventListener("click", (ev) => {
        ev.stopPropagation();
        onStationClick(s.id);
      });

      // Keep terminal labels cleanly offset away from parked railcar capsules
      let dx = 12, dy = 2.5, anchor = "start";
      if (s.is_terminal) {
        if (s.compact.includes("O'Hare")) { dx = -4; dy = -16; anchor = "middle"; }
        else if (s.compact.includes("Linden")) { dx = -10; dy = 2; anchor = "end"; }
        else if (s.compact.includes("Dempster")) { dx = -10; dy = 3; anchor = "end"; }
        else if (s.compact.includes("Howard")) { dx = 14; dy = -4; anchor = "start"; }
        else if (s.compact.includes("Kimball")) { dx = -10; dy = -12; anchor = "end"; }
        else if (s.compact.includes("Harlem")) { dx = -4; dy = -15; anchor = "middle"; }
        else if (s.compact.includes("Forest Park")) { dx = -10; dy = 14; anchor = "end"; }
        else if (s.compact.includes("Cermak")) { dx = -8; dy = 15; anchor = "end"; }
        else if (s.compact.includes("Midway")) { dx = -12; dy = 13; anchor = "end"; }
        else if (s.compact.includes("Ashland")) { dx = -8; dy = 16; anchor = "end"; }
        else if (s.compact.includes("Cottage")) { dx = 14; dy = 10; anchor = "start"; }
        else if (s.compact.includes("95th")) { dx = 12; dy = 4; anchor = "start"; }
      } else if (s.loop_side === "left") { dx = -12; dy = 2.5; anchor = "end"; }
      else if (s.loop_side === "right") { dx = 12; dy = 2.5; anchor = "start"; }
      else if (s.loop_side === "above") { dx = 0; dy = -11; anchor = "middle"; }
      else if (s.loop_side === "below") { dx = 0; dy = 14; anchor = "middle"; }

      const txt = el("text", {
        x: s.x + dx, y: s.y + dy, "text-anchor": anchor,
        "font-size": s.is_terminal ? 11.2 : 8.5,
        class: "sta-label", "data-sid": s.id,
        "data-bx": s.x, "data-by": s.y, "data-dx": dx, "data-dy": dy,
        "data-term": s.is_terminal ? "1" : "0",
        "data-xfer": s.is_transfer ? "1" : "0",
        "data-loop": s.loop_side ? "1" : "0",
      }, gLbl);
      txt.textContent = s.compact;
      txt.addEventListener("click", (ev) => {
        ev.stopPropagation();
        onStationClick(s.id);
      });
    }

    updateZoomScaledLayers();
    updateLabelVisibility();
    updateLoopArrowVisibility();
  }

  function updateLoopArrowVisibility() {
    $("layer-loop-arrows").style.display = cam.zoom >= NET.thresholds.loop_arrows_min_zoom ? "" : "none";
  }

  function updateLabelVisibility() {
    const inv = strokeScale();
    const labels = $("layer-labels").querySelectorAll("text.sta-label");
    const fs = 10.6 * inv;
    for (const t of labels) {
      const sid = t.getAttribute("data-sid");
      const isTerm = t.getAttribute("data-term") === "1";
      const isXfer = t.getAttribute("data-xfer") === "1";
      const isLoop = t.getAttribute("data-loop") === "1";
      let show = false;
      if (labelMode === "All") show = true;
      else if (labelMode === "Off") show = pinnedStations.has(sid);
      else {
        if (isTerm) show = true;
        else if (isXfer && cam.zoom >= 2.2) show = true;
        else if (isLoop && cam.zoom >= 3.2) show = true;
        else if (cam.zoom >= 4.0) show = true;
      }
      t.style.display = show ? "" : "none";
      if (show) {
        const bx = Number(t.getAttribute("data-bx"));
        const by = Number(t.getAttribute("data-by"));
        const dx = Number(t.getAttribute("data-dx"));
        const dy = Number(t.getAttribute("data-dy"));
        const offMul = isLoop ? Math.max(inv, 0.25) * 1.45 : inv;
        t.setAttribute("x", (bx + dx * offMul).toFixed(2));
        t.setAttribute("y", (by + dy * offMul).toFixed(2));
        t.setAttribute("font-size", (isTerm ? fs * 1.06 : fs * 0.88).toFixed(2));
        t.setAttribute("stroke-width", (2.8 * inv).toFixed(2));
      }
    }
  }

  function renderBunching() {
    const gB = $("layer-bunching");
    const gA = $("layer-bunching-arrows");
    gB.innerHTML = gA.innerHTML = "";
    if (!STATE || !STATE.show_bunching) return;

    const inv = strokeScale();
    for (const b of STATE.bunched_edges) {
      if (!visibleLines.has(b.route) || b.points.length < 2) continue;
      const pa = ptsAttr(b.points);
      el("polyline", {
        points: pa, fill: "none", stroke: "#0f172a", "stroke-width": 13.8 * inv,
        "stroke-linecap": "round", "stroke-linejoin": "round", "stroke-opacity": 0.16,
      }, gB);
      el("polyline", {
        points: pa, fill: "none", stroke: "#efff00", "stroke-width": 12.2 * inv,
        "stroke-linecap": "round", "stroke-linejoin": "round", filter: "url(#bunch-glow)",
      }, gB);
      el("polyline", {
        points: pa, fill: "none", stroke: "#ffffff", "stroke-width": 6.6 * inv,
        "stroke-linecap": "round", "stroke-linejoin": "round",
      }, gB);
      el("polyline", {
        points: pa, fill: "none", stroke: NET.lines[b.route].color, "stroke-width": 4.3 * inv,
        "stroke-linecap": "round", "stroke-linejoin": "round",
      }, gB);
      if (b.mid) {
        const [mx, my, nx, ny] = b.mid;
        const tx = mx + nx * (9 * inv), ty = my + ny * (9 * inv);
        const sx = mx + nx * (27 * inv), sy = my + ny * (27 * inv);
        el("line", {
          x1: sx, y1: sy, x2: tx, y2: ty, stroke: "#0f172a", "stroke-width": 3.8 * inv, "stroke-linecap": "round",
        }, gA);
        el("line", {
          x1: sx, y1: sy, x2: tx, y2: ty, stroke: "#efff00", "stroke-width": 2.2 * inv, "stroke-linecap": "round",
        }, gA);
        const ang = Math.atan2(ty - sy, tx - sx) * 180 / Math.PI;
        const tip = el("g", { transform: `translate(${tx} ${ty}) rotate(${ang}) scale(${inv})` }, gA);
        el("polygon", { points: "2,0 -7,-4.6 -7,4.6", fill: "#efff00", stroke: "#0f172a", "stroke-width": 1.0 }, tip);
      }
    }
  }

  function renderSelectedStationRings() {
    const gR = $("layer-station-rings");
    gR.innerHTML = "";
    if (!STATE || !selectedTrainKey) return;
    const tr = STATE.trains.find((t) => t.key === selectedTrainKey);
    if (!tr) return;
    const pairs = [
      [tr.nearest_id, NET.colors.nearest_ring],
      [tr.next_id, NET.colors.next_ring],
    ];
    const inv = strokeScale();
    for (const [sid, col] of pairs) {
      const s = NET.stations.find((st) => st.id === sid);
      if (!s) continue;
      el("line", {
        x1: s.pa[0], y1: s.pa[1], x2: s.pb[0], y2: s.pb[1],
        stroke: col, "stroke-width": 15 * inv, "stroke-dasharray": `${4 * inv},${3 * inv}`, "stroke-linecap": "round", fill: "none",
      }, gR);
      el("line", {
        x1: s.pa[0], y1: s.pa[1], x2: s.pb[0], y2: s.pb[1],
        stroke: "#ffffff", "stroke-width": 10 * inv, "stroke-linecap": "round", fill: "none",
      }, gR);
    }
  }

  /**
   * Build SVG path for Concept C · Mini Railcar Capsule:
   * smoothly rounded rear tail (rBack = H/2) + flatter rounded 'L' cab front (rFront).
   */
  function railcarPath(L, H, pad = 0) {
    const x0 = -(L / 2 + pad);
    const x1 = (L / 2 + pad);
    const y0 = -(H / 2 + pad);
    const y1 = (H / 2 + pad);
    const h = H + pad * 2;
    const rBack = h / 2;
    const rFront = Math.min(h * 0.26, 3.4 * strokeScale() + pad * 0.5);
    return `M ${x0 + rBack} ${y0} L ${x1 - rFront} ${y0} Q ${x1} ${y0} ${x1} ${y0 + rFront} L ${x1} ${y1 - rFront} Q ${x1} ${y1} ${x1 - rFront} ${y1} L ${x0 + rBack} ${y1} A ${rBack} ${rBack} 0 0 1 ${x0 + rBack} ${y0} Z`;
  }

  function renderTrains() {
    const gT = $("layer-trains");
    gT.innerHTML = "";
    if (!STATE) return;

    const vis = STATE.trains.filter((t) => visibleLines.has(t.route));
    const inv = strokeScale();
    const showTimer = cam.zoom >= NET.thresholds.counter_min_zoom;

    // Exact Concept C proportions: wider capsule when zoomed to house crisp inline "25s" directly on line body
    const carLen = (showTimer ? 34 : 23) * inv;
    const carWid = (showTimer ? 15.5 : 12.2) * inv;
    const touchDist = (showTimer ? 28 : 20) * inv;

    const overlapSet = new Set();
    for (let i = 0; i < vis.length; i++) {
      for (let j = i + 1; j < vis.length; j++) {
        if (vis[i].route !== vis[j].route) continue;
        const d = Math.hypot(vis[i].x - vis[j].x, vis[i].y - vis[j].y);
        if (d <= touchDist) { overlapSet.add(vis[i].key); overlapSet.add(vis[j].key); }
      }
    }

    for (const tr of vis) {
      const isSel = tr.key === selectedTrainKey;
      const isHov = tr.key === hoveredTrainKey;
      const isOv = overlapSet.has(tr.key);
      const rad = (tr.heading - 90) * Math.PI / 180;
      const cosR = Math.cos(rad), sinR = Math.sin(rad);
      const rightX = -sinR, rightY = cosR;

      const scaleBoost = (isSel || isHov) ? 1.12 : 1.0;
      const L = (isOv ? carLen * 0.86 : carLen) * scaleBoost;
      const W = (isOv ? carWid * 0.88 : carWid) * scaleBoost;
      const off = isOv ? (W * 0.52) : 0;
      const cx = tr.x + rightX * off;
      const cy = tr.y + rightY * off;

      const g = el("g", { class: "train-g", "data-key": tr.key }, gT);
      const rotG = el("g", { transform: `translate(${cx.toFixed(2)} ${cy.toFixed(2)}) rotate(${(tr.heading - 90).toFixed(1)})` }, g);

      // Outer Status Ring (Concept C spec: solid purple Delayed, dashed amber Holding, crisp dark Selected)
      if (isSel || isHov) {
        el("path", {
          d: railcarPath(L, W, 3.0 * inv),
          fill: "none", stroke: "#0f172a", "stroke-width": 2.2 * inv,
        }, rotG);
      } else if (tr.is_holding) {
        el("path", {
          d: railcarPath(L, W, 3.2 * inv),
          fill: "none", stroke: "#d97706", "stroke-width": 2.2 * inv,
          "stroke-dasharray": `${3.4 * inv},${2.2 * inv}`, "stroke-linecap": "round",
        }, rotG);
      } else if (tr.is_delayed) {
        el("path", {
          d: railcarPath(L, W, 3.0 * inv),
          fill: "#ffffff", stroke: "#7e22ce", "stroke-width": 2.5 * inv,
        }, rotG);
      }

      // Main Concept C Mini Railcar Capsule body (solid CTA line color + crisp white halo)
      el("path", {
        d: railcarPath(L, W, 0),
        fill: tr.line_color, stroke: "#ffffff", "stroke-width": 1.35 * inv,
        filter: "url(#capsule-shadow)",
      }, rotG);

      // Leading vertical white-bordered status-color windshield slot (NO triangle chevron!)
      const winW = (showTimer ? 4.4 : 4.2) * inv * scaleBoost;
      const winH = Math.max(2.6 * inv, W - 3.8 * inv);
      const winPadRight = 1.9 * inv * scaleBoost;
      const winX = (L / 2) - winW - winPadRight;
      el("rect", {
        x: winX, y: -winH / 2, width: winW, height: winH,
        rx: Math.min(1.4 * inv, winW * 0.35),
        fill: tr.age_color, stroke: "#ffffff", "stroke-width": 1.25 * inv,
      }, rotG);

      // Upright inline age counter ("25s") rendered DIRECTLY on the line-color body (NO dark pill box!)
      if (showTimer && tr.age_sec >= 0) {
        const label = tr.age_sec < 1000 ? `${tr.age_sec}s` : `${Math.floor(tr.age_sec / 60)}m`;
        const fs = 8.4 * inv * scaleBoost;
        // Shift text slightly behind the front windshield so it centers cleanly in the solid body
        const bodyShift = -(winW + winPadRight) * 0.48;
        const tx = cx + cosR * bodyShift;
        const ty = cy + sinR * bodyShift;
        const tt = el("text", {
          x: tx.toFixed(2), y: (ty + fs * 0.34).toFixed(2),
          "text-anchor": "middle",
          "font-size": fs.toFixed(2), "font-weight": 800,
          "font-family": "Inter,Segoe UI,sans-serif",
          fill: tr.text_color,
          "pointer-events": "none",
        }, g);
        tt.textContent = label;
      }

      g.addEventListener("mouseenter", () => {
        hoveredTrainKey = tr.key;
        showTrainCallout(tr);
      });
      g.addEventListener("mouseleave", () => {
        if (hoveredTrainKey === tr.key) hoveredTrainKey = null;
        if (selectedTrainKey) {
          const sel = STATE.trains.find((t) => t.key === selectedTrainKey);
          if (sel) showTrainCallout(sel);
        } else if (!selectedStationId) {
          hideCallout();
        }
      });
      g.addEventListener("click", (ev) => {
        ev.stopPropagation();
        selectTrainByKey(tr.key);
      });
    }
  }

  function selectTrainByKey(key) {
    if (!STATE) return;
    const tr = STATE.trains.find((t) => t.key === key);
    if (!tr) return;
    selectedTrainKey = tr.key;
    selectedStationId = null;
    renderSelectedStationRings();
    renderTrains();
    updateDetailCard();
    renderTable();
    showTrainCallout(tr);
  }

  function positionCallout(wx, wy) {
    const stage = $("map-stage").getBoundingClientRect();
    const pt = worldToScreen(wx, wy);
    callout.classList.remove("hidden");
    const cw = callout.offsetWidth || 240;
    const ch = callout.offsetHeight || 130;
    const drawerEl = $("drawer");
    const maxRight = drawerEl.classList.contains("collapsed") ? stage.width - 16 : drawerEl.getBoundingClientRect().left - stage.left - 14;
    let left = pt.x + 20;
    let top = pt.y - ch * 0.5;
    if (left + cw > maxRight) left = pt.x - cw - 20;
    left = Math.max(132, Math.min(maxRight - cw, left));
    top = Math.max(72, Math.min(stage.height - ch - 62, top));
    callout.style.left = `${left}px`;
    callout.style.top = `${top}px`;
  }

  function hideCallout() { callout.classList.add("hidden"); }

  function showTrainCallout(tr) {
    const etaTime = tr.eta_label.split(" (")[0];
    const sm = tr.smooth
      ? `<div class="muted" style="margin-top:4px;font-size:9.5px">Smooth: ${tr.smooth.holding_name ? `Holding at ${tr.smooth.holding_name}` : `${tr.smooth.speed_mph} mph · ${tr.smooth.phase}`} (${tr.smooth.offset})</div>`
      : "";
    callout.style.borderColor = tr.line_color;
    callout.innerHTML = `
      <div class="callout-head">
        <span class="line-pill" style="background:${tr.line_color};color:${tr.text_color}">${tr.line_short}</span>
        <span>Train #${tr.run}</span>
        ${tr.is_delayed ? `<span class="eta-chip delayed">Delayed</span>` : ""}
      </div>
      <div><b>Dir:</b> ${tr.dir_label}</div>
      <div><b>Nearest:</b> ${tr.nearest_name} (${tr.nearest_mi} mi)</div>
      <div><b>Next:</b> ${tr.next_name}</div>
      <div><b>ETA:</b> <span class="mono">${compactEta(tr)}</span> <span class="muted">(${etaTime})</span></div>
      <div class="muted" style="font-size:9.5px;margin-top:3px">Moved: ${tr.moved_label} · prdt ${tr.prdt_label}</div>
      ${sm}
    `;
    positionCallout(tr.x, tr.y);
  }

  async function onStationClick(sid) {
    selectedTrainKey = null;
    if (labelMode === "Off") {
      if (pinnedStations.has(sid)) pinnedStations.delete(sid);
      else pinnedStations.add(sid);
      $("btn-clear-pins").disabled = pinnedStations.size === 0;
      updateLabelVisibility();
    }
    if (selectedStationId === sid) {
      selectedStationId = null;
      hideCallout();
      renderSelectedStationRings();
      return;
    }
    selectedStationId = sid;
    renderSelectedStationRings();
    const s = NET.stations.find((st) => st.id === sid);
    if (!s) return;
    const res = await fetch(`/api/station/${encodeURIComponent(sid)}`);
    if (!res.ok) return;
    const data = await res.json();
    const primaryCol = data.lines[0] ? data.lines[0].color : "#0f172a";
    callout.style.borderColor = primaryCol;
    const badges = data.lines.map((l) => `<span class="line-pill" style="background:${l.color};color:${l.text_color}">${l.short}</span>`).join(" ");
    const dirs = data.directions.map((d) => {
      const rows = d.trains.length
        ? d.trains.map((t) => `<div class="callout-row"><span><b style="color:${t.line_color}">●</b> ${t.line_short} #${t.run} → ${t.dest}</span><span class="eta-chip ${t.is_delayed ? "delayed" : (t.is_due ? "due" : "")}">${t.eta}</span></div>`).join("")
        : `<div class="muted" style="font-size:9.5px">No approaching trains</div>`;
      return `<div class="callout-dir">▸ ${d.dir}</div>${rows}`;
    }).join("");
    callout.innerHTML = `<div class="callout-head">${data.name} ${badges}</div>${dirs}`;
    positionCallout(s.x, s.y);
  }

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
    const arcLen = 22;
    const arc = $("rate-arc");
    arc.setAttribute("stroke-dashoffset", (arcLen * (1 - frac)).toFixed(2));
    arc.setAttribute("stroke", frac >= 0.9 ? "#ef4444" : (frac >= 0.65 ? "#f59e0b" : "#22c55e"));
    $("telemetry-text").textContent = `${rl.tx_1m}/${rl.max_1m} · ${formatDayQuota(rl.tx_day)}/${formatDayQuota(rl.max_day)}`;
    $("quota-wrap").title = `${STATE.status_message} · Next poll: ${STATE.polling_active ? `${rl.next_poll_s}s` : "PAUSED"}`;

    const toast = $("status-toast");
    if (STATE.status_is_error) {
      toast.textContent = STATE.status_message;
      toast.classList.remove("hidden");
    } else {
      toast.classList.add("hidden");
    }

    const bs = $("btn-smooth");
    bs.className = `rail-btn${STATE.smooth_mode ? " active-smooth" : ""}`;

    const bb = $("btn-bunching");
    bb.className = `rail-btn${STATE.show_bunching ? " active-bunch" : ""}`;

    const k = STATE.kpis;
    $("log-count").textContent = (k.edge_events || k.pair_events) ? `${k.edge_events}E·${k.pair_events}P` : "0";
    $("kpi-active").textContent = k.active;
    $("kpi-due").textContent = k.due;
    $("kpi-bunch").textContent = k.bunching;
    $("kpi-delay").textContent = k.delayed;
    $("active-count-pill").textContent = k.active;
    $("kpi-bunch-card").classList.toggle("alert-bunch", k.bunching > 0);
    $("kpi-delay-card").classList.toggle("alert-delay", k.delayed > 0);
  }

  function renderTable() {
    if (!STATE) return;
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

    const tb = $("trains-tbody");
    tb.innerHTML = rows.map((t) => {
      const ink = lineTextInk(t.route, t.line_color);
      const etaTime = t.eta_label.split(" (")[0];
      const chipCls = t.is_delayed ? "delayed" : (t.is_due ? "due" : "");
      return `
        <tr data-key="${t.key}" class="${t.key === selectedTrainKey ? "selected" : ""}">
          <td class="run-cell" style="--line-col:${t.line_color};--line-ink:${ink}">${t.run}</td>
          <td class="line-cell" style="--line-ink:${ink}">${t.line_short}</td>
          <td>${t.dir_label}</td>
          <td>${t.nearest_name}</td>
          <td>${t.next_name}</td>
          <td class="eta-cell"><span class="eta-time">${etaTime}</span><span class="eta-chip ${chipCls}">${compactEta(t)}</span></td>
          <td class="age-cell age-${t.tag}">${formatCompactAge(t.age_label)}</td>
        </tr>
      `;
    }).join("");

    for (const trEl of tb.querySelectorAll("tr")) {
      trEl.addEventListener("click", () => {
        const key = trEl.getAttribute("data-key");
        const t = STATE.trains.find((x) => x.key === key);
        if (!t) return;
        selectedTrainKey = key;
        selectedStationId = null;
        cam.cx = t.x + (320 / cam.zoom); // keep selected car centered in the open left half
        cam.cy = t.y;
        if (cam.zoom < 3.2) cam.zoom = 3.6;
        applyCamera();
        renderSelectedStationRings();
        renderTable();
        updateDetailCard();
        showTrainCallout(t);
      });
    }
  }

  function updateDetailCard() {
    const body = $("detail-body");
    if (!selectedTrainKey || !STATE) {
      body.textContent = "Click any train marker on the map or row above to inspect.";
      return;
    }
    const t = STATE.trains.find((x) => x.key === selectedTrainKey);
    if (!t) {
      body.textContent = "Selected train is no longer active.";
      return;
    }
    const etaTime = t.eta_label.split(" (")[0];
    const sm = t.smooth ? `\nSmooth Mode: ${t.smooth.holding_name ? `Holding at ${t.smooth.holding_name}` : `${t.smooth.speed_mph} mph (${t.smooth.phase})`} · Δ ${t.smooth.offset}` : "";
    body.textContent = `Run #${t.run}  ·  ${t.line_name}  ·  ${t.dir_label} (${t.heading_raw}°)\nNearest: ${t.nearest_name} (${t.nearest_mi} mi)  ·  Next: ${t.next_name}\nETA: ${compactEta(t)} (${etaTime})  ·  Last Moved: ${t.moved_label}\nPrediction (prdt): ${t.prdt_label} (${t.prdt_age})  ·  Feed (tmst): ${STATE.api_ts}${sm}`;
  }

  function renderBunchModal() {
    if (!STATE) return;
    const eList = $("bunch-edges-list");
    const pList = $("bunch-pairs-list");
    eList.innerHTML = STATE.bunching_log.edges.length
      ? STATE.bunching_log.edges.map((e) => `<div class="modal-row" data-route="${e.route}" data-from="${e.from}" data-to="${e.to}"><span><b>${e.label}</b></span><span><span class="modal-badge ${e.active ? "active" : "cleared"}">${e.active ? "ACTIVE" : "Cleared"}</span> ×${e.count}</span></div>`).join("")
      : `<div class="empty-note">No bunching events recorded yet.</div>`;
    pList.innerHTML = STATE.bunching_log.pairs.length
      ? STATE.bunching_log.pairs.map((p) => `<div class="modal-row" data-fwd="${p.fwd}"><span>${p.label}</span><span class="mono"><b>×${p.count}</b></span></div>`).join("")
      : `<div class="empty-note">No bunched train pairs recorded yet.</div>`;
    for (const r of eList.querySelectorAll(".modal-row")) {
      r.addEventListener("click", () => {
        const route = r.getAttribute("data-route");
        visibleLines.add(route);
        syncLineChips();
        renderTracksAndStations();
        const sA = NET.stations.find((s) => s.id === r.getAttribute("data-from"));
        const sB = NET.stations.find((s) => s.id === r.getAttribute("data-to"));
        if (sA && sB) {
          cam.zoom = Math.max(cam.zoom, 4.8);
          cam.cx = (sA.x + sB.x) / 2 + (190 / cam.zoom);
          cam.cy = (sA.y + sB.y) / 2;
          applyCamera();
        }
        $("bunch-modal").classList.add("hidden");
      });
    }
    for (const r of pList.querySelectorAll(".modal-row")) {
      r.addEventListener("click", () => {
        const t = STATE.trains.find((x) => x.key === r.getAttribute("data-fwd"));
        if (t) {
          visibleLines.add(t.route); syncLineChips(); renderTracksAndStations();
          selectedTrainKey = t.key; cam.zoom = Math.max(cam.zoom, 4.8);
          cam.cx = t.x + (190 / cam.zoom); cam.cy = t.y;
          applyCamera(); renderSelectedStationRings(); updateDetailCard(); showTrainCallout(t);
        }
        $("bunch-modal").classList.add("hidden");
      });
    }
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
      b.textContent = lineShortBadge[code] || l.short;
      b.addEventListener("click", () => {
        if (visibleLines.has(code)) visibleLines.delete(code);
        else visibleLines.add(code);
        syncLineChips();
        renderTracksAndStations();
        renderBunching();
        renderTrains();
        renderTable();
      });
      host.appendChild(b);
    }
  }

  async function postControl(action, value = null) {
    const res = await fetch("/api/control", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, value }),
    });
    if (res.ok) {
      STATE = await res.json();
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
    if (hoveredTrainKey && STATE) {
      const h = STATE.trains.find((t) => t.key === hoveredTrainKey);
      if (h) showTrainCallout(h);
    } else if (selectedTrainKey && STATE) {
      const s = STATE.trains.find((t) => t.key === selectedTrainKey);
      if (s) showTrainCallout(s);
    }
  }

  async function fetchState() {
    try {
      const res = await fetch("/api/state", { cache: "no-store" });
      if (res.ok) { STATE = await res.json(); renderAll(); }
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
    pollTimer = setTimeout(fetchState, (STATE && STATE.smooth_mode) ? 120 : 800);
  }

  function bindEvents() {
    $("btn-live").addEventListener("click", () => { if (STATE && STATE.simulation_mode) postControl("toggle_mode"); });
    $("btn-sim").addEventListener("click", () => { if (STATE && !STATE.simulation_mode) postControl("toggle_mode"); });
    $("btn-refresh").addEventListener("click", () => postControl("refresh"));
    $("btn-pause").addEventListener("click", () => postControl("toggle_polling"));
    $("poll-slider").addEventListener("input", (e) => { $("poll-value").textContent = `${e.target.value}s`; });
    $("poll-slider").addEventListener("change", (e) => postControl("set_poll_interval", Number(e.target.value)));
    $("btn-smooth").addEventListener("click", () => postControl("toggle_smooth"));
    $("btn-bunching").addEventListener("click", () => postControl("toggle_bunching"));
    $("btn-log").addEventListener("click", () => { renderBunchModal(); $("bunch-modal").classList.remove("hidden"); });
    $("btn-close-bunch").addEventListener("click", () => $("bunch-modal").classList.add("hidden"));
    $("btn-reset-bunch").addEventListener("click", () => postControl("reset_bunching_counts"));
    $("btn-lines-all").addEventListener("click", () => { NET.route_order.forEach((c) => visibleLines.add(c)); syncLineChips(); renderTracksAndStations(); renderBunching(); renderTrains(); renderTable(); });
    $("btn-lines-none").addEventListener("click", () => { visibleLines.clear(); syncLineChips(); renderTracksAndStations(); renderBunching(); renderTrains(); renderTable(); });
    $("btn-labels").addEventListener("click", () => {
      labelMode = LABEL_MODES[(LABEL_MODES.indexOf(labelMode) + 1) % LABEL_MODES.length];
      $("btn-labels").textContent = `Labels: ${labelMode}`;
      updateLabelVisibility();
    });
    $("btn-clear-pins").addEventListener("click", () => { pinnedStations.clear(); $("btn-clear-pins").disabled = true; updateLabelVisibility(); });
    $("btn-zoom-in").addEventListener("click", () => { cam.zoom = Math.min(24, cam.zoom * 1.32); applyCamera(); });
    $("btn-zoom-out").addEventListener("click", () => { cam.zoom = Math.max(0.75, cam.zoom / 1.32); applyCamera(); });
    $("btn-loop").addEventListener("click", () => {
      cam.zoom = Math.max(5.8, NET.world.loop_zoom * 0.80);
      cam.cx = NET.world.loop_x + (250 / cam.zoom);
      cam.cy = NET.world.loop_y + (20 / cam.zoom);
      applyCamera();
    });
    $("btn-fit").addEventListener("click", () => { cam = { ...DEFAULT_CAM }; applyCamera(); });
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
    $("btn-toggle-drawer").addEventListener("click", () => {
      const dr = $("drawer");
      const collapsed = dr.classList.toggle("collapsed");
      $("btn-toggle-drawer").textContent = collapsed ? "‹" : "›";
      $("btn-toggle-drawer").classList.toggle("show", collapsed);
    });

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

    // Delegate train clicks on layer so DOM refreshes never drop a click mid-gesture
    $("layer-trains").addEventListener("pointerdown", (e) => {
      const tg = e.target.closest(".train-g");
      if (tg) { e.stopPropagation(); selectTrainByKey(tg.getAttribute("data-key")); }
    });

    // Smooth SVG pan & wheel zoom
    svg.addEventListener("pointerdown", (e) => {
      if (e.target.closest(".train-g") || e.target.closest(".sta-node") || e.target.closest(".sta-label")) return;
      drag = { x: e.clientX, y: e.clientY, cx: cam.cx, cy: cam.cy, moved: false };
      svg.classList.add("dragging");
      svg.setPointerCapture(e.pointerId);
    });
    svg.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.hypot(dx, dy) > 4) drag.moved = true;
      const m = svg.getScreenCTM();
      const s = m ? m.a : 1;
      cam.cx = drag.cx - dx / (s * cam.zoom);
      cam.cy = drag.cy - dy / (s * cam.zoom);
      applyCamera();
    });
    svg.addEventListener("pointerup", () => {
      if (drag && !drag.moved) {
        selectedTrainKey = null;
        selectedStationId = null;
        hideCallout();
        renderSelectedStationRings();
        renderTrains();
        updateDetailCard();
        renderTable();
      }
      drag = null;
      svg.classList.remove("dragging");
    });
    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      const f = e.deltaY < 0 ? 1.18 : 1 / 1.18;
      cam.zoom = Math.max(0.75, Math.min(24, cam.zoom * f));
      applyCamera();
    }, { passive: false });
    window.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        selectedTrainKey = selectedStationId = null;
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
    const res = await fetch("/api/network");
    NET = await res.json();
    buildLineChips();
    buildStaticMap();
    bindEvents();
    applyCamera();
    await fetchState();
  }

  init();
})();
