(() => {
  const $ = (id) => document.getElementById(id);
  const cl = (x) => Math.max(0, Math.min(1, x));
  const ease = (x) => {
    x = cl(x);
    return x * x * (3 - 2 * x);
  };
  const seg = (s, a, b) => ease((s - a) / (b - a));

  const stage = $("w");
  const minAliasLen = parseInt(stage?.dataset.minAlias || "5", 10);
  const supabaseUrl = (stage?.dataset.supabaseUrl || "").trim();
  const supabaseKey = (stage?.dataset.supabaseKey || "").trim();
  let sbClient = null;
  let sbAccessToken = "";
  let currentLinks = [];
  let currentFilter = "active";
  let lastCreatedLink = null;

  function getCookie(name) {
    const match = document.cookie.match(new RegExp("(^| )" + name + "=([^;]+)"));
    return match ? decodeURIComponent(match[2]) : "";
  }

  function getOwnerToken() {
    let tok = localStorage.getItem("pluck_owner_token") || getCookie("pluck_owner");
    if (!tok) {
      tok = Array.from(crypto.getRandomValues(new Uint8Array(16)))
        .map((b) => b.toString(16).padStart(2, "0"))
        .join("");
      localStorage.setItem("pluck_owner_token", tok);
    }
    return tok;
  }

  function apiHeaders() {
    const headers = {
      "Content-Type": "application/json",
      "X-CSRFToken": getCookie("csrftoken"),
      "X-Owner-Token": getOwnerToken(),
    };
    if (sbAccessToken) {
      headers["Authorization"] = `Bearer ${sbAccessToken}`;
    }
    return headers;
  }

  // ---- Supabase Google OAuth ----
  function updateAuthButton(session) {
    const btn = $("auth-btn");
    if (!btn || !sbClient) return;
    btn.style.display = "inline-flex";
    if (session?.user) {
      sbAccessToken = session.access_token || "";
      const label = session.user.user_metadata?.full_name || session.user.email || "Account";
      btn.textContent = `${label.split(" ")[0]} · Sign out`;
      btn.onclick = async () => {
        await sbClient.auth.signOut();
        sbAccessToken = "";
        updateAuthButton(null);
        loadLinks();
      };
    } else {
      sbAccessToken = "";
      btn.textContent = "Sign in with Google";
      btn.onclick = async () => {
        await sbClient.auth.signInWithOAuth({
          provider: "google",
          options: { redirectTo: window.location.origin },
        });
      };
    }
  }

  if (supabaseUrl && supabaseKey && window.supabase?.createClient) {
    sbClient = window.supabase.createClient(supabaseUrl, supabaseKey);
    sbClient.auth.getSession().then(({ data }) => {
      updateAuthButton(data?.session || null);
      if (data?.session) loadLinks();
    });
    sbClient.auth.onAuthStateChange((_event, session) => {
      updateAuthButton(session || null);
      loadLinks();
    });
  }

  // ---- QR Code Builder & Contrast Checker ----
  function hexToRgb(hex) {
    const clean = hex.replace("#", "");
    const num = parseInt(clean, 16);
    return [(num >> 16) & 255, (num >> 8) & 255, num & 255];
  }

  function luminance([r, g, b]) {
    const a = [r, g, b].map((v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * a[0] + 0.7152 * a[1] + 0.0722 * a[2];
  }

  function contrastRatio(hex1, hex2) {
    const l1 = luminance(hexToRgb(hex1));
    const l2 = luminance(hexToRgb(hex2));
    const bright = Math.max(l1, l2);
    const dark = Math.min(l1, l2);
    return (bright + 0.05) / (dark + 0.05);
  }

  const DEFAULT_QR_URL = "https://pluck-url.vercel.app/";

  function buildQrSvg(text, opts = {}) {
    const ec = opts.ec || "M";
    const fg = opts.fg || "#0b0c10";
    const bg = opts.bg || "#ffffff";
    const logo = opts.logo || "none";
    const q = qrcode(0, ec);
    q.addData(text || DEFAULT_QR_URL);
    q.make();

    const count = q.getModuleCount();
    const margin = 2;
    const size = count + margin * 2;
    let rects = `<rect width="${size}" height="${size}" fill="${bg}"/>`;
    for (let r = 0; r < count; r++) {
      for (let c = 0; c < count; c++) {
        if (q.isDark(r, c)) {
          rects += `<rect x="${c + margin}" y="${r + margin}" width="1" height="1" fill="${fg}"/>`;
        }
      }
    }

    let centerOverlay = "";
    if (logo !== "none") {
      const box = size * 0.24;
      const cx = size / 2;
      const cy = size / 2;
      centerOverlay += `<rect x="${cx - box / 2}" y="${cy - box / 2}" width="${box}" height="${box}" rx="${box * 0.22}" fill="${bg}" stroke="${fg}" stroke-width="0.4"/>`;
      if (logo === "star") {
        const s = box * 0.34;
        centerOverlay += `<path fill="#e6b85c" d="M${cx} ${cy - s} Q${cx + s * 0.2} ${cy - s * 0.2} ${cx + s} ${cy} Q${cx + s * 0.2} ${cy + s * 0.2} ${cx} ${cy + s} Q${cx - s * 0.2} ${cy + s * 0.2} ${cx - s} ${cy} Q${cx - s * 0.2} ${cy - s * 0.2} ${cx} ${cy - s} Z"/>`;
      } else {
        centerOverlay += `<text x="${cx}" y="${cy + box * 0.22}" text-anchor="middle" font-family="Georgia,serif" font-weight="700" font-size="${box * 0.62}" fill="${fg}">P</text>`;
      }
    }

    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${size} ${size}" shape-rendering="crispEdges">${rects}${centerOverlay}</svg>`;
  }

  function downloadSvg(svgString, filename) {
    const blob = new Blob([svgString], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  }

  function downloadPngFromSvg(svgString, filename, px = 512) {
    const img = new Image();
    const svgBlob = new Blob([svgString], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(svgBlob);
    img.onload = () => {
      const canvas = document.createElement("canvas");
      canvas.width = px;
      canvas.height = px;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0, px, px);
      URL.revokeObjectURL(url);
      const a = document.createElement("a");
      a.href = canvas.toDataURL("image/png");
      a.download = filename;
      a.click();
    };
    img.src = url;
  }

  function getQrOptions() {
    return {
      ec: $("qr-ec").value,
      fg: $("qr-fg").value,
      bg: $("qr-bg").value,
      logo: $("qr-logo").value,
    };
  }

  function refreshQrPreview() {
    const opts = getQrOptions();
    const ratio = contrastRatio(opts.fg, opts.bg);
    const pill = $("qr-contrast-pill");
    pill.textContent = `Contrast ${ratio.toFixed(1)}:1 ${ratio >= 3 ? "✓" : "⚠ Low"}`;
    pill.classList.toggle("warn", ratio < 3);

    const target = $("qu").value.trim() || DEFAULT_QR_URL;
    $("qr").style.background = opts.bg;
    $("qr").innerHTML = buildQrSvg(target, opts);
  }

  refreshQrPreview();
  ["qr-ec", "qr-fg", "qr-bg", "qr-logo"].forEach((id) => {
    $(id).addEventListener("change", () => {
      if (id === "qr-logo" && $("qr-logo").value !== "none" && $("qr-ec").value === "L") {
        $("qr-ec").value = "H";
      }
      refreshQrPreview();
    });
  });

  $("qb").onclick = () => {
    const u = $("qu").value.trim();
    if (!u) {
      $("qm").textContent = "Paste a URL first.";
      $("qm").className = "status-line err";
      return;
    }
    refreshQrPreview();
    $("qm").textContent = "Your custom QR code is ready to save.";
    $("qm").className = "status-line ok";
  };

  $("btn-qr-svg").onclick = () => {
    const u = $("qu").value.trim() || DEFAULT_QR_URL;
    downloadSvg(buildQrSvg(u, getQrOptions()), "pluckurl-qr.svg");
  };

  $("btn-qr-png").onclick = () => {
    const u = $("qu").value.trim() || DEFAULT_QR_URL;
    downloadPngFromSvg(buildQrSvg(u, getQrOptions()), "pluckurl-qr.png");
  };

  // ---- Advanced Builder Fields Toggle ----
  $("toggle-adv").onclick = () => {
    $("adv-fields").classList.toggle("show");
  };

  // ---- Live Alias Validation & Availability Check ----
  let aliasTimer = null;
  $("al").addEventListener("input", () => {
    clearTimeout(aliasTimer);
    const val = $("al").value.trim();
    const msg = $("msg");
    if (!val) {
      msg.textContent = `Alias must be at least ${minAliasLen} characters (or leave blank for random).`;
      msg.className = "status-line";
      return;
    }
    if (val.length < minAliasLen) {
      msg.textContent = `Alias needs ${minAliasLen - val.length} more character(s) (${val.length}/${minAliasLen}).`;
      msg.className = "status-line err";
      return;
    }
    if (!/^[A-Za-z0-9_-]+$/.test(val)) {
      msg.textContent = "Only letters, numbers, hyphens, and underscores allowed.";
      msg.className = "status-line err";
      return;
    }
    msg.textContent = "Checking alias availability...";
    msg.className = "status-line";
    aliasTimer = setTimeout(async () => {
      try {
        const res = await fetch(`/api/check-alias/?alias=${encodeURIComponent(val)}`);
        const data = await res.json();
        msg.textContent = data.message;
        msg.className = "status-line " + (data.available ? "ok" : "err");
      } catch {
        msg.textContent = "Could not verify alias right now.";
      }
    }, 260);
  });

  // ---- Safety Unfurl Check ----
  $("btn-unfurl").onclick = async () => {
    const url = $("lu").value.trim();
    const box = $("unfurl-box");
    if (!url) {
      box.textContent = "Enter a URL first to run a safety check.";
      box.className = "show";
      return;
    }
    box.textContent = "Inspecting destination URL...";
    box.className = "show";
    try {
      const res = await fetch("/api/unfurl/", {
        method: "POST",
        headers: apiHeaders(),
        body: JSON.stringify({ url }),
      });
      const data = await res.json();
      if (!res.ok || !data.safe) {
        box.innerHTML = `<span style="color:#ff8e8e">✖ Blocked: ${data.error || "Unsafe URL"}</span>`;
      } else {
        box.innerHTML = `<span style="color:#7fe3a8">✓ Safe (${data.https ? "HTTPS" : "HTTP"})</span> — <b>${escapeHtml(data.title || data.hostname)}</b><br><span style="color:#b6c2d4">${escapeHtml(data.description || "")}</span>`;
      }
    } catch {
      box.textContent = "Unable to check URL preview.";
    }
  };

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ---- Create Short Link ----
  $("pb").onclick = async () => {
    const long_url = $("lu").value.trim();
    const alias = $("al").value.trim();
    const domain = $("dom").value;
    const expires_at = $("exp").value ? new Date($("exp").value).toISOString() : null;
    const max_clicks = $("cap").value ? parseInt($("cap").value, 10) : null;
    const msg = $("msg");

    msg.textContent = "Plucking link...";
    msg.className = "status-line";

    try {
      const res = await fetch("/api/links/", {
        method: "POST",
        headers: apiHeaders(),
        body: JSON.stringify({ long_url, alias, domain, expires_at, max_clicks }),
      });
      const rawText = await res.text();
      let data = {};
      try {
        data = JSON.parse(rawText);
      } catch {
        msg.textContent = `Server error (${res.status}). Check database migrations & logs.`;
        msg.className = "status-line err";
        return;
      }
      if (!res.ok) {
        msg.textContent = data.error || `Could not shorten URL (${res.status}).`;
        msg.className = "status-line err";
        return;
      }
      if (data.owner_token) {
        localStorage.setItem("pluck_owner_token", data.owner_token);
      }
      lastCreatedLink = data;
      msg.textContent = "Link created and cached!";
      msg.className = "status-line ok";

      $("post-url-text").textContent = `Plucked! ${data.display_url}`;
      $("btn-post-open").href = data.short_url;
      $("post-create-bar").classList.add("show");
      $("qu").value = data.short_url;
      refreshQrPreview();

      loadLinks();
    } catch {
      msg.textContent = "Network error while creating link.";
      msg.className = "status-line err";
    }
  };

  $("btn-post-copy").onclick = () => {
    if (!lastCreatedLink) return;
    navigator.clipboard?.writeText(lastCreatedLink.short_url).catch(() => {});
    $("btn-post-copy").textContent = "Copied ✓";
    setTimeout(() => ($("btn-post-copy").textContent = "Copy"), 1500);
  };

  $("btn-post-qr-svg").onclick = () => {
    if (!lastCreatedLink) return;
    downloadSvg(buildQrSvg(lastCreatedLink.short_url, getQrOptions()), `${lastCreatedLink.short_code}-qr.svg`);
  };

  $("btn-post-qr-png").onclick = () => {
    if (!lastCreatedLink) return;
    downloadPngFromSvg(buildQrSvg(lastCreatedLink.short_url, getQrOptions()), `${lastCreatedLink.short_code}-qr.png`);
  };

  // ---- Past Links Loading & Management ----
  function formatDateShort(iso) {
    if (!iso) return "never";
    const d = new Date(iso);
    return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
  }

  async function loadLinks() {
    const params = new URLSearchParams();
    if (currentFilter === "archived") params.set("include_archived", "1");
    if (currentFilter === "popular") params.set("sort", "popular");

    try {
      const headers = { "X-Owner-Token": getOwnerToken() };
      if (sbAccessToken) headers["Authorization"] = `Bearer ${sbAccessToken}`;
      const res = await fetch(`/api/links/?${params.toString()}`, { headers });
      const data = await res.json();
      let list = data.links || [];
      if (currentFilter === "archived") {
        list = list.filter((l) => l.is_archived);
      }
      currentLinks = list;
      renderLinks();
    } catch {
      $("list").innerHTML = `<div class="item"><h4>Unable to load links</h4></div>`;
    }
  }

  function renderLinks() {
    const container = $("list");
    if (!currentLinks.length) {
      container.innerHTML = `<div class="item"><h4>◐&nbsp; No links yet</h4><p>Scroll up to Pluck your first URL!</p></div>`;
      return;
    }

    container.innerHTML = currentLinks
      .slice(0, 8)
      .map((l) => {
        const metaParts = [`${l.click_count} clicks`, `last: ${formatDateShort(l.last_clicked_at)}`];
        if (l.max_clicks) metaParts.push(`cap: ${l.click_count}/${l.max_clicks}`);
        if (l.expires_at) metaParts.push(`exp: ${formatDateShort(l.expires_at)}`);
        if (l.is_expired) metaParts.push("EXPIRED");
        if (l.is_archived) metaParts.push("ARCHIVED");

        return `
          <div class="item" data-code="${escapeHtml(l.short_code)}">
            <div class="item-info">
              <h4>◐&nbsp; ${escapeHtml(l.display_url)}</h4>
              <p title="${escapeHtml(l.long_url)}">${escapeHtml(l.long_url)}</p>
              <em>${metaParts.join(" · ")}</em>
            </div>
            <div class="item-actions">
              <button type="button" data-act="copy">Copy</button>
              <button type="button" data-act="analytics">Analytics</button>
              ${l.is_owner ? `<button type="button" data-act="edit">Edit</button>` : ""}
              ${l.is_owner ? `<button type="button" data-act="archive">${l.is_archived ? "Unarchive" : "Archive"}</button>` : ""}
              ${l.is_owner ? `<button type="button" class="danger" data-act="delete">Delete</button>` : ""}
              <button type="button" data-act="report">Report</button>
            </div>
            <div class="q">${buildQrSvg(l.short_url)}</div>
          </div>
        `;
      })
      .join("");

    container.querySelectorAll(".item").forEach((el) => {
      const code = el.dataset.code;
      const linkObj = currentLinks.find((x) => x.short_code === code);
      if (!linkObj) return;

      el.querySelectorAll("button[data-act]").forEach((btn) => {
        btn.onclick = async () => {
          const act = btn.dataset.act;
          if (act === "copy") {
            navigator.clipboard?.writeText(linkObj.short_url).catch(() => {});
            btn.textContent = "Copied ✓";
            setTimeout(() => (btn.textContent = "Copy"), 1400);
          } else if (act === "analytics") {
            openAnalytics(code);
          } else if (act === "edit") {
            openEdit(linkObj);
          } else if (act === "archive") {
            await fetch(`/api/links/${encodeURIComponent(code)}/`, {
              method: "PATCH",
              headers: apiHeaders(),
              body: JSON.stringify({ is_archived: !linkObj.is_archived }),
            });
            loadLinks();
          } else if (act === "delete") {
            await fetch(`/api/links/${encodeURIComponent(code)}/`, {
              method: "DELETE",
              headers: apiHeaders(),
            });
            loadLinks();
          } else if (act === "report") {
            openReport(code);
          }
        };
      });
    });

    draw(Math.min(6.6, scrollY / innerHeight), performance.now() / 1000);
  }

  document.querySelectorAll(".filter-tabs button").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".filter-tabs button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentFilter = btn.dataset.filter;
      loadLinks();
    };
  });

  // ---- Modals (Analytics, Edit, Report) ----
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.onclick = () => $(btn.dataset.close).classList.remove("open");
  });

  async function openAnalytics(code) {
    $("an-title").textContent = `Analytics: /${code}`;
    $("an-summary").textContent = "Loading...";
    $("modal-analytics").classList.add("open");
    const res = await fetch(`/api/links/${encodeURIComponent(code)}/analytics/`);
    const data = await res.json();
    $("an-summary").textContent = `Total clicks: ${data.total_clicks} · Last click: ${formatDateShort(data.last_clicked_at)}`;

    const pts = data.sparkline || [];
    const maxVal = Math.max(1, ...pts.map((p) => p.clicks));
    const w = 420;
    const h = 64;
    const coords = pts.map((p, idx) => {
      const x = pts.length > 1 ? (idx / (pts.length - 1)) * w : w / 2;
      const y = h - 8 - (p.clicks / maxVal) * (h - 18);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    $("an-spark").innerHTML = `
      <svg width="100%" height="${h}" viewBox="0 0 ${w} ${h}">
        <polyline fill="none" stroke="#f2d07c" stroke-width="2.5" points="${coords.join(" ")}"/>
      </svg>
      <div style="display:flex;justify-content:space-between;font-size:11px;color:#9ea2b5;">
        ${pts.map((p) => `<span>${p.date} (${p.clicks})</span>`).join("")}
      </div>
    `;

    const renderList = (arr, key) =>
      arr && arr.length
        ? arr.map((r) => `<div class="stat-row"><span>${escapeHtml(r[key])}</span><b>${r.count}</b></div>`).join("")
        : `<div class="stat-row"><span>No data yet</span><b>0</b></div>`;

    $("an-ref").innerHTML = renderList(data.referrers, "referrer");
    $("an-dev").innerHTML =
      renderList(data.devices, "device_type") +
      `<hr style="border:0;border-top:1px solid #2e3044;margin:6px 0">` +
      renderList(data.countries, "country");
  }

  function openEdit(linkObj) {
    $("ed-code").value = linkObj.short_code;
    $("ed-title").textContent = `Edit /${linkObj.short_code}`;
    $("ed-url").value = linkObj.long_url;
    $("ed-exp").value = linkObj.expires_at ? linkObj.expires_at.slice(0, 16) : "";
    $("ed-cap").value = linkObj.max_clicks || "";
    $("ed-msg").textContent = "";
    $("modal-edit").classList.add("open");
  }

  $("ed-save").onclick = async () => {
    const code = $("ed-code").value;
    const payload = {
      long_url: $("ed-url").value.trim(),
      expires_at: $("ed-exp").value ? new Date($("ed-exp").value).toISOString() : null,
      max_clicks: $("ed-cap").value ? parseInt($("ed-cap").value, 10) : null,
    };
    const res = await fetch(`/api/links/${encodeURIComponent(code)}/`, {
      method: "PATCH",
      headers: apiHeaders(),
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      $("ed-msg").textContent = data.error || "Update failed.";
      $("ed-msg").className = "status-line err";
      return;
    }
    $("modal-edit").classList.remove("open");
    loadLinks();
  };

  function openReport(code) {
    $("rp-code").value = code;
    $("rp-title").textContent = `Report /${code}`;
    $("rp-details").value = "";
    $("rp-msg").textContent = "";
    $("modal-report").classList.add("open");
  }

  $("rp-submit").onclick = async () => {
    const short_code = $("rp-code").value;
    const reason = $("rp-reason").value;
    const details = $("rp-details").value.trim();
    const res = await fetch("/api/report/", {
      method: "POST",
      headers: apiHeaders(),
      body: JSON.stringify({ short_code, reason, details }),
    });
    const data = await res.json();
    $("rp-msg").textContent = data.message || data.error || "Submitted.";
    $("rp-msg").className = "status-line " + (res.ok ? "ok" : "err");
    if (res.ok) {
      setTimeout(() => $("modal-report").classList.remove("open"), 1100);
    }
  };

  // ---- Starfield, Shooting Star, PluckVerse & Scroll Timeline ----
  let R = 1;
  const rnd = () => (R = (R * 16807) % 2147483647) / 2147483647;
  const starsCanvas = $("stars");
  starsCanvas.width = 1440;
  starsCanvas.height = 1440;
  const sc = starsCanvas.getContext("2d");
  for (let i = 0; i < 1200; i++) {
    const bright = 0.25 + rnd() * 0.75;
    sc.fillStyle = `rgba(226,232,255,${bright})`;
    sc.beginPath();
    sc.arc(rnd() * 1440, rnd() * 1440, 0.6 + rnd() * 1.4, 0, 7);
    sc.fill();
  }

  const f = $("fx").getContext("2d");
  const dust = [...Array(150)].map(() => [rnd(), rnd() - 0.5, rnd(), rnd()]);

  function star(x, y, r, a) {
    f.save();
    f.translate(x, y);
    f.rotate(a);
    f.fillStyle = "#fff5d8";
    f.shadowColor = "#f6d38e";
    f.shadowBlur = 45;
    f.beginPath();
    for (let i = 0; i < 10; i++) {
      const k = i % 2 ? r * 0.45 : r;
      const g = (i * Math.PI) / 5;
      f.lineTo(k * Math.sin(g), -k * Math.cos(g));
    }
    f.fill();
    f.restore();
  }

  const isMobile = () => innerWidth <= 900;
  const fxCanvas = $("fx");

  function drawFx(s, t) {
    f.clearRect(0, 0, 1280, 720);
    const g = seg(s, 0.4, 1.1) * (1 - seg(s, 2.8, 3.4));
    if (g <= 0) return;
    f.globalAlpha = g;
    const p = cl((s - 1) / 1);
    const x = 1120 - 480 * p;
    const y = 40 + 570 * p * p * 0.4 + 570 * p * 0.6;
    const hit = seg(s, 1.95, 2.35);
    if (hit > 0) {
      const gl = f.createRadialGradient(640, 610, 0, 640, 610, 420);
      gl.addColorStop(0, `rgba(246,211,142,${0.5 * hit})`);
      gl.addColorStop(0.4, `rgba(90,60,140,${0.28 * hit})`);
      gl.addColorStop(1, "transparent");
      f.fillStyle = gl;
      f.fillRect(0, 0, 1280, 720);
    }
    f.fillStyle = "#07080c";
    f.beginPath();
    f.moveTo(0, 720);
    for (let i = 0; i <= 64; i++) {
      f.lineTo(i * 20, 640 + Math.sin(i * 0.23) * 18 + Math.sin(i * 1.7) * 4);
    }
    f.lineTo(1280, 720);
    f.fill();

    for (let i = 0; i < 6; i++) {
      const k = cl(hit * 1.6 - i * 0.1);
      if (k) {
        f.strokeStyle = `rgba(246,211,142,${0.55 - i * 0.07})`;
        f.lineWidth = 1.5;
        f.beginPath();
        f.ellipse(640, 620, (90 + i * 95) * k, (15 + i * 15) * k, 0, 0, 7);
        f.stroke();
      }
    }
    if (s > 1) {
      if (hit < 1 && p > 0) {
        const tr = f.createLinearGradient(x, y, x + 380, y - 430);
        tr.addColorStop(0, `rgba(246,211,142,${0.85 * (1 - hit)})`);
        tr.addColorStop(1, "transparent");
        f.fillStyle = tr;
        f.beginPath();
        f.moveTo(x - 18, y - 14);
        f.lineTo(x + 380, y - 430);
        f.lineTo(x + 18, y + 15);
        f.fill();
      }
      star(x, y, 36, p * 7);
    }
    if (hit) {
      dust.forEach((d) => {
        const u = (d[0] + t * 0.12) % 1;
        f.fillStyle = `rgba(246,218,150,${(1 - u) * hit})`;
        f.beginPath();
        f.arc(640 + d[1] * u * 800, 615 - u * 260 * d[2], 1 + d[3] * 2, 0, 7);
        f.fill();
      });
    }
    f.globalAlpha = 1;
  }

  function draw(s, t) {
    $("c0").style.backgroundPositionX = -t * 22 + "px";
    $("c1").style.backgroundPositionX = -t * 45 - 500 + "px";
    if (isMobile()) {
      const verseEl = $("verse");
      const verseMid = verseEl ? verseEl.offsetTop + verseEl.offsetHeight * 0.35 : innerHeight;
      const ms = cl(scrollY / Math.max(1, verseMid)) * 2.35;
      const fadeOut = seg(scrollY, verseMid + 80, verseMid + 360) * 1.1;
      $("moon").style.transform = `translateY(${ms * 75}px) rotate(${t * 0.4}deg)`;
      $("moon").style.opacity = Math.max(0.2, 1 - ms * 0.3);
      drawFx(ms + fadeOut, t);
      return;
    }
    $("moon").style.transform = `translateY(${(seg(s, 0.2, 1.3) - seg(s, 4.4, 4.6)) * 460}px) rotate(${t * 0.4}deg)`;
    $("moon").style.opacity = 1 - seg(s, 0.6, 1.3) + seg(s, 4.6, 5.4) * 0.3;
    $("home").style.transform = `translateY(${-seg(s, 0.1, 1) * 420}px)`;
    $("home").style.opacity = 1 - seg(s, 0.3, 0.9);
    $("home").style.pointerEvents = s < 1.2 ? "auto" : "none";

    drawFx(s, t);

    const v = seg(s, 2.2, 2.6) * (1 - seg(s, 2.85, 3.2));
    $("verse").style.opacity = v;
    $("verse").style.transform = `scale(${0.85 + 0.15 * seg(s, 2.2, 2.6) + seg(s, 2.85, 3.2) * 0.25})`;

    const k = seg(s, 3.1, 3.7);
    const out = seg(s, 4.6, 5.1);
    $("ttl").style.opacity = seg(s, 3, 3.4);
    $("cu").style.transform = `translateX(${-(1 - k) * 700}px)`;
    $("cq").style.transform = `translateX(${(1 - k) * 700}px)`;
    $("pluck").style.transform = `translateY(${-out * 760}px)`;
    $("pluck").style.visibility = s > 2.95 && s < 5.1 ? "visible" : "hidden";

    $("past").style.visibility = s > 4.7 ? "visible" : "hidden";
    const h = seg(s, 4.8, 5.2);
    const up = seg(s, 5.7, 6.6) * 420;
    $("ph-wrap").style.opacity = h * (1 - cl(up / 90));
    $("ph-wrap").style.transform = `translateY(${(1 - h) * 60 - up}px)`;
    $("past-toolbar").style.opacity = h * (1 - cl(up / 140));
    $("past-toolbar").style.transform = `translateY(${(1 - h) * 60 - up}px)`;

    [...$("list").children].forEach((d, i) => {
      const a = seg(s, 5.0 + i * 0.18, 5.35 + i * 0.18);
      const Y = 250 + i * 164 - up;
      d.style.top = Y + "px";
      d.style.opacity = a * cl((Y - 40) / 90);
      d.style.transform = `translateY(${(1 - a) * 140}px)`;
    });

    document.querySelectorAll("nav .m a").forEach((a, i) => {
      a.className = i === (s < 3 ? 0 : s < 4.8 ? 1 : 2) ? "on" : "";
    });
  }

  const vh = () => innerHeight;
  const go = (s) => {
    if (isMobile()) {
      const targetId = s < 2 ? "home" : s < 5 ? "pluck" : "past";
      $(targetId)?.scrollIntoView({ behavior: "smooth" });
      return;
    }
    scrollTo({ top: s * vh(), behavior: "smooth" });
  };
  document.querySelectorAll("nav .m a").forEach((a) => (a.onclick = () => go(+a.dataset.s)));
  $("now").onclick = () => go(3.8);

  function fit() {
    const kCover = Math.max(innerWidth / 1280, innerHeight / 720);
    if (fxCanvas) {
      fxCanvas.style.transform = `scale(${kCover}) translate(-50%,-50%)`;
    }
    if (isMobile()) {
      stage.style.transform = "";
      return;
    }
    const kContain = Math.min(innerWidth / 1280, innerHeight / 720);
    stage.style.transform = `translate(-50%, 0) scale(${kContain})`;
  }
  fit();
  onresize = fit;

  loadLinks();
  (function loop(t) {
    draw(Math.min(6.6, scrollY / vh()), t / 1000);
    requestAnimationFrame(loop);
  })(0);
})();
