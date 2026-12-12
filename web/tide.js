/* Tide Sync demo — vanilla JS, zero external resources.
   Simulation with synthetic contact patterns. Custody moves only on
   ACCEPT (completed by CUSTODY_ACK); refusal keeps custody with sender. */
"use strict";

/* Embedded fallback benchmark numbers: the committed seed-42 results from
   bench/benchmark.py, shown ONLY when ../bench/results.json cannot be
   loaded, and the page labels them as fallback. */
var FALLBACK_RESULTS = {
  seed: 42,
  synthetic: true,
  generated_by: "embedded fallback (bench/results.json not loaded)",
  scenarios: {
    satellite: {
      tide:  { sent: 300, delivered: 232, delivery_rate: 0.773333, mean_latency_s: 27889.338,  bytes_per_delivered: 953970.578,  expired_undelivered: 68 },
      naive: { sent: 300, delivered: 178, delivery_rate: 0.593333, mean_latency_s: 14244.627,  bytes_per_delivered: 1081569.955, expired_undelivered: 122 }
    },
    rural: {
      tide:  { sent: 75, delivered: 63, delivery_rate: 0.84,     mean_latency_s: 173570.595, bytes_per_delivered: 821238.508,  expired_undelivered: 12 },
      naive: { sent: 75, delivered: 44, delivery_rate: 0.586667, mean_latency_s: 70403.639,  bytes_per_delivered: 1102982.432, expired_undelivered: 31 }
    },
    ship: {
      tide:  { sent: 110, delivered: 107, delivery_rate: 0.972727, mean_latency_s: 169517.705, bytes_per_delivered: 1042866.505, expired_undelivered: 3 },
      naive: { sent: 110, delivered: 0,   delivery_rate: 0.0,      mean_latency_s: null,       bytes_per_delivered: null,        expired_undelivered: 110 }
    }
  }
};

var SCENARIOS = {
  satellite: {
    title: "Satellite passes — shore → satellite → shore",
    relayName: "Satellite",
    relaySub: "relay · custodian",
    period: 28,
    windowA: [0, 7],    // Shore A <-> relay, seconds within each period
    windowB: [14, 21],  // relay <-> Shore B (phase-offset per hop)
    spawnEvery: 8,
    relayCapacity: 3,
    ttlScale: 1,
    blurb: "Windows every cycle, phase-offset per hop: a bundle waits at the satellite for the next pass."
  },
  rural: {
    title: "Rural daily link — shore → rural relay → shore",
    relayName: "Rural relay",
    relaySub: "relay · custodian",
    period: 44,
    windowA: [0, 5],
    windowB: [22, 27],
    spawnEvery: 9,
    relayCapacity: 3,
    ttlScale: 1.5,
    blurb: "One short window per long cycle per hop. Short expiries die waiting; priority-by-expiry decides who goes first."
  },
  ship: {
    title: "Ship ferry — port A → ferry → port B",
    relayName: "Ferry",
    relaySub: "carries custody",
    period: 36,
    windowA: [0, 6],    // ferry docked at port A
    windowB: [18, 24],  // ferry docked at port B; no window at sea
    spawnEvery: 8,
    relayCapacity: 4,
    ttlScale: 1.2,
    blurb: "No link at sea: the ferry's store is the link. Custody rides with the ship between ports."
  }
};

var PRIORITIES = [
  { name: "BULK", value: 0 },
  { name: "NORMAL", value: 1 },
  { name: "URGENT", value: 2 }
];
var PRIORITY_PATTERN = [1, 2, 1, 0, 1, 1, 2, 0]; // NORMAL, URGENT, ...

var NODE_POS = { a: { x: 150, y: 215 }, b: { x: 770, y: 215 } };
var SLOT_OFFSETS = [
  [-82, -34], [82, -34], [-82, 34], [82, 34],
  [0, -84], [0, 88], [-82, -96], [82, 96]
];

var state = null;
var rafId = null;
var lastFrame = null;
var lastPanelUpdate = 0;

function $(id) { return document.getElementById(id); }

function mulberry32(seed) {
  var t = seed >>> 0;
  return function () {
    t += 0x6D2B79F5;
    var r = Math.imul(t ^ (t >>> 15), 1 | t);
    r ^= r + Math.imul(r ^ (r >>> 7), 61 | r);
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
}

function scenario() { return SCENARIOS[state.scenarioName]; }

function relayPos() {
  var phase = state.clock % scenario().period;
  if (state.scenarioName === "ship") {
    // Docked at A, sails to B, docked at B, sails back.
    var x;
    if (phase < 6) x = 330;
    else if (phase < 18) x = 330 + (590 - 330) * (phase - 6) / 12;
    else if (phase < 24) x = 590;
    else x = 590 - (590 - 330) * (phase - 24) / 12;
    return { x: x, y: 252 };
  }
  if (state.scenarioName === "satellite") {
    var a = (phase / scenario().period) * Math.PI * 2;
    return { x: 460 + 55 * Math.sin(a), y: 140 + 18 * Math.cos(a) };
  }
  return { x: 460, y: 150 }; // rural relay: fixed tower
}

function nodePos(id) {
  if (id === "relay") return relayPos();
  return NODE_POS[id];
}

function nodeName(id) {
  if (id === "a") return "Shore A";
  if (id === "b") return "Shore B";
  return scenario().relayName;
}

function windowState(win) {
  var period = scenario().period;
  var phase = state.clock % period;
  var open = phase >= win[0] && phase < win[1];
  var cycle = Math.floor(state.clock / period);
  return {
    open: open,
    cycle: cycle,
    closesIn: open ? win[1] - phase : null,
    opensIn: open ? 0 : (phase < win[0] ? win[0] - phase : period - phase + win[0])
  };
}

function queueOrder(bundles) {
  // queue_key from the contract: (-priority, expires_at, created_at, id)
  return bundles.slice().sort(function (x, y) {
    if (y.priority !== x.priority) return y.priority - x.priority;
    if (x.expiresAt !== y.expiresAt) return x.expiresAt - y.expiresAt;
    if (x.createdAt !== y.createdAt) return x.createdAt - y.createdAt;
    return x.id < y.id ? -1 : 1;
  });
}

function logEvent(text) {
  var log = $("log");
  var li = document.createElement("li");
  li.textContent = "t=" + Math.floor(state.clock) + "s — " + text;
  log.appendChild(li);
  while (log.children.length > 30) log.removeChild(log.firstChild);
  log.scrollTop = log.scrollHeight;
}

function spawnBundle() {
  state.counter += 1;
  var priority = PRIORITY_PATTERN[(state.counter - 1) % PRIORITY_PATTERN.length];
  var base = priority === 2 ? 42 : priority === 1 ? 68 : 96;
  var ttl = (base + state.rng() * 22) * scenario().ttlScale;
  var bundle = {
    id: "b-" + state.counter,
    priority: priority,
    sizeKb: 2 + Math.floor(state.rng() * 38),
    createdAt: state.clock,
    expiresAt: state.clock + ttl,
    ttl: ttl,
    holder: "a",
    hops: 0,
    history: ["Shore A"],
    transit: null,
    status: "held", // held | transit | delivered | expired
    finishedAt: null,
    refusedCycle: -1
  };
  state.bundles.push(bundle);
  state.created += 1;
  logEvent(bundle.id + " created at Shore A (" + PRIORITIES[priority].name +
    ", expires in " + Math.round(ttl) + "s). Custody: Shore A.");
}

function heldBy(id) {
  return state.bundles.filter(function (b) {
    return b.status === "held" && b.holder === id;
  });
}

function tryStartTransfer() {
  if (state.bundles.some(function (b) { return b.status === "transit"; })) return;
  var wA = windowState(scenario().windowA);
  var wB = windowState(scenario().windowB);

  // Destination-first: relay -> Shore B before Shore A -> relay.
  var legs = [];
  if (wB.open) legs.push({ from: "relay", to: "b", win: wB });
  if (wA.open) legs.push({ from: "a", to: "relay", win: wA });

  for (var i = 0; i < legs.length; i++) {
    var leg = legs[i];
    var candidates = queueOrder(heldBy(leg.from)).filter(function (b) {
      return b.expiresAt - state.clock > 2; // never transfer expired/near-expiry
    });
    if (!candidates.length) continue;
    var bundle = candidates[0];

    if (leg.to === "relay" && heldBy("relay").length >= scenario().relayCapacity) {
      if (bundle.refusedCycle !== leg.win.cycle) {
        bundle.refusedCycle = leg.win.cycle;
        state.refused += 1;
        logEvent("OFFER " + bundle.id + " → " + nodeName("relay") +
          ": REFUSE (store full). Custody stays with Shore A.");
      }
      continue;
    }

    bundle.status = "transit";
    bundle.transit = { from: leg.from, to: leg.to, t: 0, dur: 1.4 };
    logEvent("OFFER " + bundle.id + " " + nodeName(leg.from) + " → " +
      nodeName(leg.to) + ": ACCEPT. Custody moves on CUSTODY_ACK.");
    return;
  }
}

function finishTransfer(bundle) {
  var to = bundle.transit.to;
  bundle.transit = null;
  bundle.holder = to;
  bundle.hops += 1;
  bundle.history.push(nodeName(to));
  if (to === "b") {
    bundle.status = "delivered";
    bundle.finishedAt = state.clock;
    state.delivered += 1;
    logEvent("CUSTODY_ACK " + bundle.id + ": DELIVERED at Shore B after " +
      bundle.hops + " hops (" + bundle.history.join(" → ") + ").");
  } else {
    bundle.status = "held";
    logEvent("CUSTODY_ACK " + bundle.id + ": custody now " + nodeName(to) +
      " (hop " + bundle.hops + ").");
  }
}

function tick(dt) {
  state.clock += dt;

  state.spawnTimer -= dt;
  if (state.spawnTimer <= 0) {
    spawnBundle();
    state.spawnTimer = scenario().spawnEvery;
  }

  // Expiry: countdowns run whether or not a window is open.
  state.bundles.forEach(function (b) {
    if ((b.status === "held") && state.clock >= b.expiresAt) {
      b.status = "expired";
      b.finishedAt = state.clock;
      state.expired += 1;
      logEvent(b.id + " EXPIRED undelivered in custody of " +
        nodeName(b.holder) + ". Purged; never transferred after expiry.");
    }
  });

  // Drop long-finished bundles from the stage/list.
  state.bundles = state.bundles.filter(function (b) {
    return b.finishedAt === null || state.clock - b.finishedAt < 7;
  });

  tryStartTransfer();

  state.bundles.forEach(function (b) {
    if (b.status === "transit") {
      b.transit.t += dt;
      if (b.transit.t >= b.transit.dur) finishTransfer(b);
    }
  });
}

function bundlePos(bundle, slotIndex) {
  if (bundle.status === "transit") {
    var from = nodePos(bundle.transit.from);
    var to = nodePos(bundle.transit.to);
    var k = Math.min(1, bundle.transit.t / bundle.transit.dur);
    return { x: from.x + (to.x - from.x) * k, y: from.y + (to.y - from.y) * k - 30 };
  }
  var base = nodePos(bundle.holder);
  var off = SLOT_OFFSETS[slotIndex % SLOT_OFFSETS.length];
  return { x: base.x + off[0], y: base.y + off[1] };
}

function esc(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function renderStage() {
  var sc = scenario();
  var rp = relayPos();
  var wA = windowState(sc.windowA);
  var wB = windowState(sc.windowB);

  var linkA = $("link-a"), linkB = $("link-b");
  linkA.setAttribute("x2", rp.x); linkA.setAttribute("y2", rp.y);
  linkB.setAttribute("x1", rp.x); linkB.setAttribute("y1", rp.y);
  linkA.setAttribute("class", "link" + (wA.open ? " open" : ""));
  linkB.setAttribute("class", "link" + (wB.open ? " open" : ""));

  var labelA = $("link-a-label"), labelB = $("link-b-label");
  labelA.setAttribute("x", (NODE_POS.a.x + rp.x) / 2);
  labelA.setAttribute("y", Math.min(NODE_POS.a.y, rp.y) - 22);
  labelB.setAttribute("x", (NODE_POS.b.x + rp.x) / 2);
  labelB.setAttribute("y", Math.min(NODE_POS.b.y, rp.y) - 22);
  labelA.textContent = wA.open
    ? "window OPEN · closes " + Math.ceil(wA.closesIn) + "s"
    : "window CLOSED · opens " + Math.ceil(wA.opensIn) + "s";
  labelB.textContent = wB.open
    ? "window OPEN · closes " + Math.ceil(wB.closesIn) + "s"
    : "window CLOSED · opens " + Math.ceil(wB.opensIn) + "s";
  labelA.setAttribute("class", "link-label" + (wA.open ? " open" : ""));
  labelB.setAttribute("class", "link-label" + (wB.open ? " open" : ""));

  var circle = $("relay-circle");
  circle.setAttribute("cx", rp.x); circle.setAttribute("cy", rp.y);
  var name = $("relay-name"), sub = $("relay-sub"), count = $("node-relay-count");
  name.setAttribute("x", rp.x); name.setAttribute("y", rp.y - 7);
  sub.setAttribute("x", rp.x); sub.setAttribute("y", rp.y + 15);
  count.setAttribute("x", rp.x); count.setAttribute("y", rp.y + 77);
  name.textContent = sc.relayName;
  sub.textContent = sc.relaySub;

  $("node-a-count").textContent = "holding " + heldBy("a").length + " bundles";
  count.textContent = "holding " + heldBy("relay").length + " / " +
    sc.relayCapacity + " bundles";
  $("node-b-count").textContent = "delivered " + state.delivered + " bundles";

  $("window-status").textContent =
    "Window status: Shore A ↔ " + sc.relayName + " " +
    (wA.open ? "OPEN (closes in " + Math.ceil(wA.closesIn) + "s)"
             : "CLOSED (opens in " + Math.ceil(wA.opensIn) + "s)") +
    " · " + sc.relayName + " ↔ Shore B " +
    (wB.open ? "OPEN (closes in " + Math.ceil(wB.closesIn) + "s)"
             : "CLOSED (opens in " + Math.ceil(wB.opensIn) + "s)") +
    ". " + sc.blurb;

  // Bundles, slotted around their custodian.
  var slots = { a: 0, relay: 0, b: 0 };
  var html = "";
  state.bundles.forEach(function (b) {
    var slot = b.status === "transit" ? 0 : slots[b.holder]++;
    var pos = bundlePos(b, slot);
    var cls = "bundle " + PRIORITIES[b.priority].name.toLowerCase() +
      (b.status === "expired" ? " expired" : "") +
      (b.status === "delivered" ? " delivered" : "");
    var statusWord = b.status === "expired" ? "EXPIRED"
      : b.status === "delivered" ? "DELIVERED"
      : b.status === "transit" ? "custody → " + nodeName(b.transit.to)
      : "custody: " + nodeName(b.holder);
    var countdown = (b.status === "held" || b.status === "transit")
      ? " · " + Math.max(0, Math.ceil(b.expiresAt - state.clock)) + "s left"
      : "";
    html += '<g class="' + cls + '" transform="translate(' + pos.x + "," + pos.y + ')">' +
      '<rect x="-52" y="-20" width="104" height="40"></rect>' +
      "<text y=\"-2\">" + esc(b.id) + " · " + PRIORITIES[b.priority].name + "</text>" +
      '<text class="bundle-custody" y="14">' + esc(statusWord + countdown) + "</text></g>";
  });
  $("bundles").innerHTML = html;
}

function renderPanels() {
  $("stat-clock").textContent = Math.floor(state.clock) + "s";
  $("stat-created").textContent = state.created;
  $("stat-delivered").textContent = state.delivered;
  $("stat-expired").textContent = state.expired;
  $("stat-refused").textContent = state.refused;
  $("stat-held").textContent = state.bundles.filter(function (b) {
    return b.status === "held" || b.status === "transit";
  }).length;

  var queue = $("queue");
  $("queue-empty").hidden = state.bundles.length > 0;
  var ordered = queueOrder(state.bundles.filter(function (b) {
    return b.status === "held" || b.status === "transit";
  })).concat(state.bundles.filter(function (b) {
    return b.status === "delivered" || b.status === "expired";
  }));
  queue.innerHTML = ordered.map(function (b) {
    var remaining = Math.max(0, b.expiresAt - state.clock);
    var pct = Math.max(0, Math.min(100, remaining / b.ttl * 100));
    var status = b.status === "expired" ? "EXPIRED undelivered"
      : b.status === "delivered" ? "DELIVERED at Shore B"
      : b.status === "transit"
        ? "in transit, custody moving to " + nodeName(b.transit.to)
        : "custody: " + nodeName(b.holder);
    return '<li class="' + b.status + '"><strong>' + esc(b.id) + "</strong> " +
      PRIORITIES[b.priority].name + " · " + b.sizeKb + " KB · " + esc(status) +
      '<br><span class="meta">expiry countdown: ' + Math.ceil(remaining) +
      "s remaining · hops " + b.hops + " · " + esc(b.history.join(" → ")) +
      '</span><span class="bar" aria-hidden="true"><span style="width:' +
      pct.toFixed(1) + '%"></span></span></li>';
  }).join("");
}

function render() {
  renderStage();
  renderPanels();
}

function frame(now) {
  if (!state.playing) { rafId = null; lastFrame = null; return; }
  if (lastFrame === null) lastFrame = now;
  var dt = Math.min(0.1, (now - lastFrame) / 1000) * state.speed;
  lastFrame = now;
  tick(dt);
  renderStage();
  if (now - lastPanelUpdate > 250) {
    lastPanelUpdate = now;
    renderPanels();
  }
  rafId = requestAnimationFrame(frame);
}

function setPlaying(playing) {
  state.playing = playing;
  var btn = $("play-pause");
  btn.textContent = playing ? "Pause" : "Play";
  btn.setAttribute("aria-pressed", playing ? "true" : "false");
  btn.setAttribute("aria-label", playing ? "Pause simulation" : "Play simulation");
  if (playing && rafId === null) {
    lastFrame = null;
    rafId = requestAnimationFrame(frame);
  }
}

function reset(scenarioName) {
  state = {
    scenarioName: scenarioName,
    clock: 0,
    bundles: [],
    counter: 0,
    created: 0,
    delivered: 0,
    expired: 0,
    refused: 0,
    spawnTimer: SCENARIOS[scenarioName].spawnEvery,
    rng: mulberry32(42),
    playing: state ? state.playing : true,
    speed: state ? state.speed : 1
  };
  $("log").innerHTML = "";
  $("stage-title").textContent = scenario().title;
  spawnBundle();
  spawnBundle();
  spawnBundle();
  logEvent("Simulation reset: " + scenarioName +
    " scenario, synthetic contact pattern. Custody starts at Shore A.");
  render();
}

/* ---------- benchmark results ---------- */

function metric(m, keys, fallback) {
  for (var i = 0; i < keys.length; i++) {
    if (m && typeof m[keys[i]] === "number") return m[keys[i]];
  }
  return fallback;
}

function fmtLatency(seconds) {
  if (!seconds) return "—";
  if (seconds >= 86400) return (seconds / 86400).toFixed(1) + " days";
  if (seconds >= 3600) return (seconds / 3600).toFixed(1) + " h";
  return Math.round(seconds) + " s";
}

function renderBench(results, sourceText) {
  $("bench-source").textContent = sourceText;
  var rows = "";
  ["satellite", "rural", "ship"].forEach(function (name) {
    ["tide", "naive"].forEach(function (contender) {
      var m = results.scenarios && results.scenarios[name] &&
        results.scenarios[name][contender];
      if (!m) return;
      var sent = metric(m, ["sent", "bundles_sent"], 0);
      var delivered = metric(m, ["delivered", "bundles_delivered"], 0);
      var rate = metric(m, ["delivery_rate"],
        sent ? delivered / sent : 0);
      var latency = metric(m, ["mean_latency_s", "mean_latency"], 0);
      var bpd = metric(m, ["bytes_per_delivered"], 0);
      var expired = metric(m, ["expired_undelivered", "expired"], 0);
      rows += '<tr class="' + contender + '-row"><td>' + esc(name) +
        "</td><td>" + esc(contender) + "</td><td>" + delivered + " / " + sent +
        "</td><td>" + (rate * 100).toFixed(1) + "%</td><td>" +
        fmtLatency(latency) + "</td><td>" +
        (bpd ? Math.round(bpd).toLocaleString("en-US") : "—") +
        "</td><td>" + expired + "</td></tr>";
    });
  });
  $("bench-body").innerHTML = rows ||
    '<tr><td colspan="7">No benchmark rows available.</td></tr>';
}

function loadBench() {
  var controller = typeof AbortController !== "undefined"
    ? new AbortController() : null;
  var timer = controller
    ? setTimeout(function () { controller.abort(); }, 3000) : null;
  fetch("../bench/results.json", controller ? { signal: controller.signal } : {})
    .then(function (res) {
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.json();
    })
    .then(function (results) {
      if (timer) clearTimeout(timer);
      if (!results || !results.scenarios) throw new Error("unexpected shape");
      renderBench(results,
        "Loaded from bench/results.json (seed " +
        (results.seed != null ? results.seed : "?") +
        "). Synthetic contact patterns — simulation numbers, not measurements.");
    })
    .catch(function () {
      if (timer) clearTimeout(timer);
      renderBench(FALLBACK_RESULTS,
        "Fallback numbers — bench/results.json could not be loaded, so these " +
        "embedded placeholder values are shown instead. Synthetic contact " +
        "patterns; do not quote as benchmark results.");
    });
}

/* ---------- init ---------- */

function init() {
  var reduced = window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  reset("satellite");
  state.speed = parseFloat($("speed").value) || 1;

  document.querySelectorAll('input[name="scenario"]').forEach(function (radio) {
    radio.addEventListener("change", function () {
      if (radio.checked) reset(radio.value);
    });
  });
  $("play-pause").addEventListener("click", function () {
    setPlaying(!state.playing);
  });
  $("step").addEventListener("click", function () {
    setPlaying(false);
    tick(1);
    render();
  });
  $("reset").addEventListener("click", function () {
    reset(state.scenarioName);
  });
  $("speed").addEventListener("change", function () {
    state.speed = parseFloat($("speed").value) || 1;
  });

  if (reduced) {
    $("motion-note").hidden = false;
    setPlaying(false); // stepped mode; user may still press Play
  } else {
    setPlaying(true);
  }

  loadBench();
  $("loading").hidden = true;
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
