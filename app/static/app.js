"use strict";
(function () {
  var TZ = "Europe/Prague";
  var PAGE = 50;
  var PHASES = {
    baseline: "Running: baseline…", testing: "Running: testing…",
    retry_wait: "Running: retry pending…", post: "Running: finishing…", saving: "Running: saving…"
  };

  var state = {
    status: null, records: [], summary: null, shown: PAGE, metric: "download",
    lastRunning: false, lastRecordId: undefined, charts: {}, pollTimer: null
  };

  // ---------- helpers ----------
  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function f1(v) { return isNum(v) ? v.toFixed(1) : "–"; }
  var fmtTime = new Intl.DateTimeFormat("en-GB", { timeZone: TZ, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  var fmtDate = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" });
  var fmtShort = new Intl.DateTimeFormat("en-GB", { timeZone: TZ, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  var fmtDay = new Intl.DateTimeFormat("en-GB", { timeZone: TZ, day: "numeric", month: "short" });
  function toDate(iso) { var d = new Date(iso); return isNaN(d) ? null : d; }
  function timeOf(iso) { var d = toDate(iso); return d ? fmtTime.format(d) : "–"; }
  function dateOf(iso) { var d = toDate(iso); return d ? fmtDate.format(d) : "–"; }
  function shortOf(iso) { var d = toDate(iso); return d ? fmtShort.format(d) : "–"; }

  function showError(msg) {
    var el = $("error-bar");
    if (msg) { el.textContent = msg; el.hidden = false; } else { el.hidden = true; }
  }

  function api(path, opts) {
    return fetch(path, opts).then(function (r) {
      return r.text().then(function (t) {
        var body = null;
        try { body = t ? JSON.parse(t) : null; } catch (e) { /* not json */ }
        if (!r.ok) {
          var err = new Error((body && body.detail != null) ? detailText(body.detail) : ("HTTP " + r.status));
          err.status = r.status; err.body = body;
          throw err;
        }
        return body;
      });
    });
  }
  function detailText(d) {
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      return d.map(function (x) {
        if (x && typeof x === "object") {
          var loc = Array.isArray(x.loc) ? x.loc.filter(function (p) { return p !== "body"; }).join(".") : "";
          return (loc ? loc + ": " : "") + (x.msg || JSON.stringify(x));
        }
        return String(x);
      }).join("; ");
    }
    try { return JSON.stringify(d); } catch (e) { return String(d); }
  }

  function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  function colors() {
    return {
      text: cssVar("--text"), muted: cssVar("--muted"), border: cssVar("--border"), card: cssVar("--card"),
      dl: cssVar("--dl"), ul: cssVar("--ul"), rtt: cssVar("--rtt"), bad: cssVar("--bad"), accent: cssVar("--accent"),
      excl: cssVar("--excl")
    };
  }

  // ---------- status ----------
  function renderStatus() {
    var s = state.status;
    if (!s) return;
    var pill = $("status-pill");
    if (s.running) {
      pill.textContent = PHASES[s.phase] || "Running…";
      pill.className = "pill running";
    } else {
      pill.textContent = s.next_run ? "Next test " + timeOf(s.next_run) : "Idle";
      pill.className = "pill";
    }
    $("unifi-pill").textContent = "UniFi: " + (s.unifi_configured ? "connected" : "not configured");
    var btn = $("run-btn");
    var blocked = !!s.running || s.manual_allowed === false;
    btn.disabled = blocked;
    var reason = s.running ? "A test is already running" : (s.manual_allowed === false ? (s.manual_block_reason || "Manual test not allowed now") : "");
    btn.title = reason;
    if (!$("run-msg").dataset.sticky) $("run-msg").textContent = (!s.running && s.manual_allowed === false && s.manual_block_reason) ? s.manual_block_reason : "";
    $("version").textContent = "Version " + (s.version || "–");
  }

  function pollStatus() {
    clearTimeout(state.pollTimer);
    api("/api/status").then(function (s) {
      showError("");
      var was = state.lastRunning;
      state.status = s;
      renderStatus();
      var changed = state.lastRecordId !== undefined && s.last_record_id !== state.lastRecordId;
      var finished = was && !s.running;
      state.lastRunning = !!s.running;
      state.lastRecordId = s.last_record_id;
      if (finished || changed) loadData();
      renderEmpty();
    }).catch(function (e) {
      showError("Status unavailable: " + e.message);
    }).then(function () {
      state.pollTimer = setTimeout(pollStatus, state.status && state.status.running ? 2000 : 5000);
    });
  }

  function runNow() {
    var btn = $("run-btn"), msg = $("run-msg");
    btn.disabled = true;
    msg.dataset.sticky = "1";
    msg.className = "small muted";
    msg.textContent = "Starting…";
    api("/api/run", { method: "POST" }).then(function () {
      msg.textContent = "Test started.";
      state.lastRunning = true;
      pollStatus();
    }).catch(function (e) {
      msg.className = "small msg-bad";
      msg.textContent = e.status === 409 ? e.message : "Could not start: " + e.message;
      pollStatus();
    }).then(function () {
      setTimeout(function () { delete msg.dataset.sticky; }, 8000);
    });
  }

  // ---------- data ----------
  function loadData() {
    return Promise.all([api("/api/measurements"), api("/api/summary")]).then(function (r) {
      showError("");
      state.records = (r[0] && r[0].records) || [];
      state.summary = r[1];
      renderAll();
    }).catch(function (e) {
      showError("Could not load data: " + e.message);
    });
  }

  function okRecords() {
    return state.records.filter(function (r) { return r.status === "ok" && r.result; });
  }
  // ok tests that count: not left out by the other-traffic limit (computed by the server)
  function countedRecords() {
    return okRecords().filter(function (r) { return !r.excluded; });
  }
  function limitInfo() { return (state.summary && state.summary.other_limit) || {}; }
  function exclusionText(ex) {
    if (!ex) return "";
    var parts = (ex.nok || []).map(function (k) {
      return "UniFi data nok " + (k === "during" ? "during" : "before") + " the test";
    });
    if (ex.hits && ex.hits.length) {
      parts.push("other traffic " + ex.hits.map(function (h) {
        return (h.window === "during" ? "during" : "before") + " the test " + (h.direction === "dw" ? "down " : "up ") + f1(h.other_mbps) + " Mb/s";
      }).join(", ") + " > limit " + f1(ex.limit_mbps) + " Mb/s");
    }
    return parts.length ? "Left out: " + parts.join("; ") : "";
  }
  function ts(r) { var d = toDate(r.started_at); return d ? d.getTime() : null; }

  function renderLimitNote() {
    var li = limitInfo(), el = $("limit-note"), n = (state.summary && state.summary.counts || {}).excluded || 0;
    if (!n && !isNum(li.limit_mbps)) { el.hidden = true; return; }
    el.hidden = false;
    el.textContent = n + (n === 1 ? " test is" : " tests are") + " left out of the charts and statistics: UniFi data nok" +
      (isNum(li.limit_mbps) ? ", or other traffic above " + f1(li.limit_mbps) + " Mb/s (before" + (li.during ? " or during" : "") + " the test)" : "") +
      ". They stay in the table.";
  }

  function renderAll() {
    renderEmpty();
    renderLimitNote();
    renderKpis();
    renderCharts();
    renderTable();
  }

  function renderEmpty() {
    var el = $("empty");
    var none = state.summary && (!state.records.length);
    if (!none) { el.hidden = true; return; }
    var s = state.status;
    el.hidden = false;
    el.textContent = "No tests yet — the first one runs at " + (s && s.next_run ? timeOf(s.next_run) : "the next slot (:55)");
  }

  // ---------- KPIs ----------
  function kpi(cls, label, value, unit, note) {
    return '<div class="kpi ' + cls + '"><div class="label">' + esc(label) + '</div><div class="value">' + value +
      (unit ? ' <span class="u">' + esc(unit) + '</span>' : "") + '</div><div class="note">' + note + '</div></div>';
  }
  function renderKpis() {
    var ok = okRecords();
    var last = ok.length ? ok[ok.length - 1] : null;
    var sm = state.summary || {};
    var counts = sm.counts || {};
    var when = last ? esc(shortOf(last.started_at)) + (last.excluded ? ' <span class="badge excluded" title="' + esc(exclusionText(last.excluded)) + '">excluded</span>' : "") : "no data";
    var h = "";
    h += kpi("dl", "Latest download", last ? esc(f1(last.result.download_mbps)) : "–", "Mb/s", when);
    h += kpi("ul", "Latest upload", last ? esc(f1(last.result.upload_mbps)) : "–", "Mb/s", when);
    h += kpi("rtt", "Latest RTT", last ? esc(f1(last.result.ping_median_ms)) : "–", "ms", when);
    var nga = sm.nga || {};
    var p5 = nga.p5 || {}, mean = nga.mean || {};
    var ratioTxt;
    if (p5.ratio_ok == null) ratioTxt = "Up ≥ Dw/3: –";
    else ratioTxt = "Up ≥ Dw/3: " + (p5.ratio_ok ? "yes" : "no") + (isNum(p5.ratio) ? " (up/down " + p5.ratio.toFixed(2) + ")" : "");
    h += kpi("nga", "NGA category (5th percentile)", '<span class="verdict">' + esc(p5.category || "–") + '</span>', "",
      "on averages: <b>" + esc(mean.category || "–") + "</b><br>" + esc(ratioTxt));
    h += kpi("cnt", "Tests ok / failed", esc(counts.ok == null ? "–" : counts.ok) + " / " + esc(counts.failed == null ? "–" : counts.failed), "",
      esc(counts.manual || 0) + " manual · " + (counts.excluded ? esc(counts.excluded) + " excluded · " : "") + esc(counts.total || 0) + " total");
    var cd = counts.complete_days;
    h += kpi("days", "Complete days (≥ 5 ok tests)", esc(cd == null ? "–" : cd), "/ 3 required", cd >= 3 ? "minimum reached" : "assignment minimum: 3 days");
    $("kpis").innerHTML = h;
  }

  // ---------- charts ----------
  function chart(id) {
    var c = state.charts[id];
    var el = $(id);
    if (!c) { c = echarts.init(el); state.charts[id] = c; }
    return c;
  }
  function baseOpts(c) {
    return {
      animation: false,
      textStyle: { color: c.text },
      grid: { left: 52, right: 20, top: 40, bottom: 70, containLabel: false },
      legend: { top: 0, textStyle: { color: c.text }, type: "scroll" },
      tooltip: { trigger: "axis", confine: true, backgroundColor: c.card, borderColor: c.border, textStyle: { color: c.text } }
    };
  }
  function timeAxis(c) {
    return {
      type: "time",
      axisLabel: {
        color: c.muted,
        formatter: function (v) { return shortOf(new Date(v).toISOString()); },
        hideOverlap: true
      },
      axisLine: { lineStyle: { color: c.border } },
      splitLine: { show: false }
    };
  }
  function valAxis(c, name) {
    return {
      type: "value", name: name, nameTextStyle: { color: c.muted }, min: 0,
      axisLabel: { color: c.muted }, splitLine: { lineStyle: { color: c.border } }
    };
  }
  function zoom(c) {
    return [
      { type: "inside", filterMode: "none" },
      { type: "slider", height: 20, bottom: 10, filterMode: "none", textStyle: { color: c.muted }, borderColor: c.border }
    ];
  }
  function tipHeader(v) { return esc(shortOf(new Date(v).toISOString())); }

  function pointData(recs, fn, c, color) {
    return recs.map(function (r) {
      var v = fn(r);
      if (!isNum(v)) return null;
      var item = { value: [ts(r), v], rec: r };
      if (r.trigger === "manual") {
        item.symbol = "diamond"; item.symbolSize = 11;
        item.itemStyle = { color: color, borderColor: c.card, borderWidth: 1 };
      }
      return item;
    }).filter(Boolean);
  }

  function failedMarks(c) {
    var data = state.records.filter(function (r) { return r.status === "failed" || r.status === "aborted"; })
      .map(function (r) { return { value: [ts(r), 0], rec: r }; });
    return {
      name: "Failed", type: "scatter", data: data, symbol: "triangle", symbolSize: 9, z: 5,
      itemStyle: { color: c.bad }, tooltip: { show: true }
    };
  }

  function lineSeries(name, data, color) {
    return {
      name: name, type: "line", data: data, symbol: "circle", symbolSize: 6, showSymbol: true,
      lineStyle: { width: 2, color: color }, itemStyle: { color: color }, connectNulls: true
    };
  }

  function axisTooltip(unit) {
    return function (params) {
      if (!params.length) return "";
      var h = tipHeader(params[0].value[0]);
      params.forEach(function (p) {
        var rec = p.data && p.data.rec;
        if (p.seriesName === "Failed") {
          h += "<br>" + p.marker + "Failed" + (rec && rec.attempts && rec.attempts.length ? ": " + esc((rec.attempts[rec.attempts.length - 1].error || "").slice(0, 120)) : "");
        } else {
          h += "<br>" + p.marker + esc(p.seriesName) + ": <b>" + esc(f1(p.value[1])) + "</b> " + unit +
            (rec && rec.trigger === "manual" ? " (manual)" : "");
        }
      });
      return h;
    };
  }

  function renderCharts() {
    if (typeof echarts === "undefined") { showError("Chart library failed to load."); return; }
    var c = colors();
    var ok = countedRecords();

    // a) speed
    var o = baseOpts(c);
    o.xAxis = timeAxis(c);
    o.yAxis = valAxis(c, "Mb/s");
    o.dataZoom = zoom(c);
    o.tooltip.formatter = axisTooltip("Mb/s");
    o.series = [
      lineSeries("Download", pointData(ok, function (r) { return r.result.download_mbps; }, c, c.dl), c.dl),
      lineSeries("Upload", pointData(ok, function (r) { return r.result.upload_mbps; }, c, c.ul), c.ul),
      failedMarks(c)
    ];
    chart("chart-speed").setOption(o, true);

    // b) rtt
    o = baseOpts(c);
    o.xAxis = timeAxis(c);
    o.yAxis = valAxis(c, "ms");
    o.dataZoom = zoom(c);
    o.tooltip.formatter = axisTooltip("ms");
    o.series = [
      lineSeries("RTT", pointData(ok, function (r) { return r.result.ping_median_ms; }, c, c.rtt), c.rtt),
      failedMarks(c)
    ];
    chart("chart-rtt").setOption(o, true);

    // c) network
    var withNet = state.records.filter(function (r) { return r.network && (r.network.baseline || r.network.during); });
    function nv(win, key) {
      return function (r) { var w = r.network && r.network[win]; return w ? w[key] : null; };
    }
    function bars(name, win, key, color) {
      return {
        name: name, type: "bar", data: pointData(withNet, nv(win, key), c, color), barMaxWidth: 9,
        itemStyle: { color: color, opacity: .85 }
      };
    }
    function dashed(name, win, key, color) {
      var s = lineSeries(name, pointData(withNet, nv(win, key), c, color), color);
      s.lineStyle = { width: 2, type: "dashed", color: color };
      s.symbolSize = 4;
      return s;
    }
    o = baseOpts(c);
    o.xAxis = timeAxis(c);
    o.yAxis = valAxis(c, "Mb/s");
    o.dataZoom = zoom(c);
    o.tooltip.formatter = function (params) {
      if (!params.length) return "";
      var h = tipHeader(params[0].value[0]);
      params.forEach(function (p) {
        var rec = p.data && p.data.rec;
        var win = /during/.test(p.seriesName) ? "during" : "baseline";
        var w = rec && rec.network && rec.network[win];
        var nok = w && (w.verdict ? w.verdict === "nok" : w.low_confidence);
        h += "<br>" + p.marker + esc(p.seriesName) + ": <b>" + esc(f1(p.value[1])) + "</b> Mb/s" + (nok ? " (nok)" : "");
      });
      var first = params[0].data && params[0].data.rec;
      if (first && first.excluded) h += "<br><i>" + esc(exclusionText(first.excluded)) + "</i>";
      return h;
    };
    o.series = [
      bars("Other download (baseline)", "baseline", "other_dw_mbps", c.dl),
      bars("Other upload (baseline)", "baseline", "other_up_mbps", c.ul),
      dashed("Other download (during)", "during", "other_dw_mbps", c.dl),
      dashed("Other upload (during)", "during", "other_up_mbps", c.ul)
    ];
    var lim = limitInfo().limit_mbps;
    if (isNum(lim)) {
      o.series[0].markLine = {
        silent: true, symbol: "none", data: [{ yAxis: lim }],
        lineStyle: { color: c.excl, type: "dotted", width: 2 },
        label: { formatter: "limit " + f1(lim), color: c.excl, position: "insideEndTop" }
      };
    }
    chart("chart-net").setOption(o, true);

    renderBox();
  }

  function renderBox() {
    var c = colors();
    var m = state.metric;
    var unit = m === "ping" ? "ms" : "Mb/s";
    var color = m === "download" ? c.dl : (m === "upload" ? c.ul : c.rtt);
    var perDay = ((state.summary && state.summary.per_day) || []).filter(function (d) { return d[m]; });
    var cats = perDay.map(function (d) { return d.date; });
    var boxes = perDay.map(function (d) {
      var b = d[m]; return [b.whisker_low, b.q1, b.median, b.q3, b.whisker_high];
    });
    var out = [], means = [];
    perDay.forEach(function (d) {
      var b = d[m];
      (b.outliers || []).forEach(function (v) { out.push([d.date, v]); });
      if (isNum(b.mean)) means.push([d.date, b.mean]);
    });
    var o = {
      animation: false,
      textStyle: { color: c.text },
      grid: { left: 52, right: 20, top: 40, bottom: 40 },
      legend: { top: 0, textStyle: { color: c.text } },
      tooltip: {
        trigger: "item", confine: true, backgroundColor: c.card, borderColor: c.border, textStyle: { color: c.text },
        formatter: function (p) {
          var d = perDay[p.dataIndex];
          if (p.seriesType === "boxplot") {
            var b = d[m];
            return esc(d.date) + " (n=" + esc(b.n) + ")<br>max (whisker): " + f1(b.whisker_high) + "<br>Q3: " + f1(b.q3) +
              "<br>median: <b>" + f1(b.median) + "</b><br>Q1: " + f1(b.q1) + "<br>min (whisker): " + f1(b.whisker_low) +
              "<br>mean: " + f1(b.mean) + " " + unit;
          }
          return esc(p.seriesName) + " " + esc(p.value[0]) + ": <b>" + f1(p.value[1]) + "</b> " + unit;
        }
      },
      xAxis: { type: "category", data: cats, axisLabel: { color: c.muted }, axisLine: { lineStyle: { color: c.border } } },
      yAxis: { type: "value", name: unit, nameTextStyle: { color: c.muted }, scale: true, axisLabel: { color: c.muted }, splitLine: { lineStyle: { color: c.border } } },
      series: [
        { name: "Box", type: "boxplot", data: boxes, itemStyle: { color: "transparent", borderColor: color, borderWidth: 2 }, boxWidth: [8, 40] },
        { name: "Outlier", type: "scatter", data: out, symbolSize: 6, itemStyle: { color: c.muted } },
        { name: "Mean", type: "scatter", data: means, symbol: "diamond", symbolSize: 8, itemStyle: { color: color, borderColor: c.card, borderWidth: 1 }, z: 5 }
      ]
    };
    chart("chart-box").setOption(o, true);
  }

  // ---------- table ----------
  function windowCell(w) {
    if (!w) return "–";
    var nok = w.verdict ? w.verdict === "nok" : !!w.low_confidence;
    var text = esc(f1(w.other_dw_mbps) + " / " + f1(w.other_up_mbps));
    if (!nok) return text;
    var why = (w.reasons && w.reasons.length) ? w.reasons.join(", ") : "low confidence";
    return '<span class="muted">' + text + '</span> <span class="badge nok" title="' + esc("automatic check: " + why) + '">nok</span>';
  }
  function renderTable() {
    var recs = state.records.slice().sort(function (a, b) { return (b.started_at || "").localeCompare(a.started_at || ""); });
    var body = $("tests-body");
    var part = recs.slice(0, state.shown);
    var html = part.map(function (r) {
      var res = r.result || {}, net = r.network || {}, env = r.env || {};
      var date = r.slot_date || dateOf(r.started_at);
      var slot = r.slot_time || timeOf(r.started_at);
      var st = r.status || "?";
      var statusCell = '<span class="badge ' + esc(st) + '">' + esc(st) + '</span>';
      if (st === "failed" || st === "aborted") {
        var att = (r.attempts && r.attempts.length) ? r.attempts[r.attempts.length - 1] : null;
        var err = att && att.error ? att.error : "no error recorded";
        statusCell = '<details><summary><span class="badge ' + esc(st) + '" title="' + esc(err) + '">' + esc(st) + '</span></summary>' +
          '<div class="err-detail">' + esc(err) +
          (att && att.screenshot ? ' <a href="/' + esc(att.screenshot) + '" target="_blank" rel="noopener">screenshot</a>' : "") +
          '</div></details>';
      }
      if (r.excluded) statusCell += '<span class="badge excluded" title="' + esc(exclusionText(r.excluded)) + '">excluded</span>';
      var link = res.result_url && /^https?:\/\//i.test(res.result_url)
        ? '<a href="' + esc(res.result_url) + '" target="_blank" rel="noopener">nettest ↗</a>' : "–";
      return "<tr>" +
        "<td>" + esc(date) + "</td><td>" + esc(slot) + "</td><td>" + esc(r.trigger || "") + "</td><td>" + statusCell + "</td>" +
        '<td class="num">' + esc(f1(res.download_mbps)) + "</td>" +
        '<td class="num">' + esc(f1(res.upload_mbps)) + "</td>" +
        '<td class="num">' + esc(f1(res.ping_median_ms)) + "</td>" +
        '<td class="num">' + esc(f1(res.jitter_ms)) + "</td>" +
        '<td class="num">' + windowCell(net.baseline) + "</td>" +
        '<td class="num">' + windowCell(net.during) + "</td>" +
        '<td class="num">' + esc(net.clients_total == null ? "–" : net.clients_total) + "</td>" +
        '<td class="num">' + esc(f1(env.cpu_max_core_pct)) + "</td>" +
        "<td>" + link + "</td></tr>";
    }).join("");
    body.innerHTML = html || '<tr><td colspan="13" class="muted">No tests yet.</td></tr>';
    var more = $("more-btn");
    more.hidden = recs.length <= state.shown;
    more.textContent = "Show more (" + (recs.length - state.shown) + " left)";
  }

  // ---------- settings ----------
  var NUMERIC = ["advertised_up_mbps", "advertised_down_mbps", "bdr_up_mbps", "bdr_down_mbps", "other_limit_mbps"];
  var CHECKBOX = ["other_limit_during"];
  var FIELDS = ["name", "provider", "technology"].concat(NUMERIC, ["netmeter_url"], CHECKBOX);
  function fillForm(form, s) {
    FIELDS.forEach(function (k) {
      var el = form.elements[k];
      if (!el || !s || s[k] === undefined) return;
      if (CHECKBOX.indexOf(k) >= 0) el.checked = s[k] === true;
      else el.value = s[k] == null ? "" : s[k];
    });
  }
  function loadSettings() {
    api("/api/settings").then(function (s) {
      fillForm(document.forms["settings-form"], s);
    }).catch(function (e) { showError("Could not load settings: " + e.message); });
  }
  function saveSettings(ev) {
    ev.preventDefault();
    var form = ev.target, body = {}, msg = $("settings-msg");
    FIELDS.forEach(function (k) {
      if (CHECKBOX.indexOf(k) >= 0) { body[k] = form.elements[k].checked; return; }
      var v = form.elements[k].value.trim();
      // numbers go as text: the server accepts "5,5" as well as "5.5" and rejects anything else
      if (NUMERIC.indexOf(k) >= 0) body[k] = v === "" ? null : v;
      else body[k] = v;
    });
    msg.className = "small muted"; msg.textContent = "Saving…";
    api("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .then(function (s) {
        msg.className = "small msg-ok"; msg.textContent = "Saved.";
        fillForm(form, s);
        loadData();  // the limit changes what the charts and statistics count
      }).catch(function (e) {
        msg.className = "small msg-bad";
        msg.textContent = e.status === 422 ? "Invalid: " + e.message : "Save failed: " + e.message;
      });
  }

  // ---------- init ----------
  function resizeAll() { Object.keys(state.charts).forEach(function (k) { state.charts[k].resize(); }); }
  function rethemeAll() { if (state.summary) renderCharts(); }

  document.addEventListener("DOMContentLoaded", function () {
    $("run-btn").addEventListener("click", runNow);
    $("more-btn").addEventListener("click", function () { state.shown += PAGE; renderTable(); });
    $("settings-form").addEventListener("submit", saveSettings);
    $("box-tabs").addEventListener("click", function (ev) {
      var b = ev.target.closest("button[data-metric]");
      if (!b) return;
      state.metric = b.dataset.metric;
      Array.prototype.forEach.call($("box-tabs").querySelectorAll("button"), function (x) {
        x.setAttribute("aria-selected", x === b ? "true" : "false");
      });
      if (state.summary) renderBox();
    });
    window.addEventListener("resize", resizeAll);
    if (window.matchMedia) {
      var mq = window.matchMedia("(prefers-color-scheme: dark)");
      if (mq.addEventListener) mq.addEventListener("change", rethemeAll);
    }
    loadSettings();
    loadData();
    pollStatus();
  });
})();
