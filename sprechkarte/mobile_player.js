/* Sprechkarte minimal iOS AnkiMobile player (loaded as _sprechkarte_player.js).
 *
 * Contract:
 *   window.SprechkarteIndex = {
 *     version: 1,
 *     speed: 1.0,
 *     autoplay: true,
 *     clozeOnly: true,
 *     cards: {
 *       "<16-hex-card-key>": {
 *         q: "_sk_....mp3" | null,
 *         a: "_sk_....mp3" | null,
 *         parts: ["_sk_....mp3" | null, ...],
 *         steps: ["_sk_....mp3" | null, ...]
 *       }
 *     }
 *   }
 *
 * All audio files are stored at 1.0x speed; desktop generation settings
 * (speed, autoplay, clozeOnly) come solely from window.SprechkarteIndex.
 * UI is intentionally minimal: animated waveform + Nochmal / Stopp, hidden
 * whenever no safe audio clip is currently available.
 */
(function (global) {
  "use strict";

  var KEY_VERSION = "v1";
  var KEY_HEX_LEN = 16;
  var SPEED_MIN = 0.5;
  var SPEED_MAX = 2.0;
  var STYLE_ID = "sk-mobile-style";
  var ROOT_ID = "sk-mobile-player";
  var IGNORE_SELECTOR = ".hint, #tags, [data-no-speech], template, script, style";

  var SOUND_RE = /\[(?:sound|anki:play):[^\]]+\]/g;
  var ZERO_WIDTH_RE = /[\u200b\u200c\u200d\ufeff\u2060]/g;
  var WS_RE = /[\s\u00a0]+/g;

  /* ---------- Pure synchronous SHA-256 (no WebCrypto / HTTPS required) ---------- */

  var SHA_K = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
  ];

  function utf8Encode(str) {
    if (typeof TextEncoder === "function") {
      return new TextEncoder().encode(str);
    }
    var bytes = [];
    for (var i = 0; i < str.length; i++) {
      var code = str.charCodeAt(i);
      if (code >= 0xd800 && code <= 0xdbff && i + 1 < str.length) {
        var next = str.charCodeAt(i + 1);
        if (next >= 0xdc00 && next <= 0xdfff) {
          code = ((code - 0xd800) << 10) + (next - 0xdc00) + 0x10000;
          i++;
        }
      }
      if (code < 0x80) {
        bytes.push(code);
      } else if (code < 0x800) {
        bytes.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
      } else if (code < 0x10000) {
        bytes.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 0x3f), 0x80 | (code & 0x3f));
      } else {
        bytes.push(
          0xf0 | (code >> 18),
          0x80 | ((code >> 12) & 0x3f),
          0x80 | ((code >> 6) & 0x3f),
          0x80 | (code & 0x3f)
        );
      }
    }
    return new Uint8Array(bytes);
  }

  function sha256Hex(str) {
    var data = utf8Encode(str);
    var bitLen = data.length * 8;
    var paddedLen = ((data.length + 9 + 63) >> 6) << 6;
    var padded = new Uint8Array(paddedLen);
    padded.set(data);
    padded[data.length] = 0x80;
    var view = new DataView(padded.buffer);
    view.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
    view.setUint32(paddedLen - 4, bitLen >>> 0, false);

    var h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
    var h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
    var w = new Int32Array(64);

    for (var offset = 0; offset < paddedLen; offset += 64) {
      for (var i = 0; i < 16; i++) {
        w[i] = view.getUint32(offset + i * 4, false);
      }
      for (var j = 16; j < 64; j++) {
        var s0 = ((w[j - 15] >>> 7) | (w[j - 15] << 25)) ^ ((w[j - 15] >>> 18) | (w[j - 15] << 14)) ^ (w[j - 15] >>> 3);
        var s1 = ((w[j - 2] >>> 17) | (w[j - 2] << 15)) ^ ((w[j - 2] >>> 19) | (w[j - 2] << 13)) ^ (w[j - 2] >>> 10);
        w[j] = (w[j - 16] + s0 + w[j - 7] + s1) | 0;
      }
      var a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
      for (var k = 0; k < 64; k++) {
        var S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
        var ch = (e & f) ^ (~e & g);
        var temp1 = (h + S1 + ch + SHA_K[k] + w[k]) | 0;
        var S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        var maj = (a & b) ^ (a & c) ^ (b & c);
        var temp2 = (S0 + maj) | 0;
        h = g; g = f; f = e; e = (d + temp1) | 0;
        d = c; c = b; b = a; a = (temp1 + temp2) | 0;
      }
      h0 = (h0 + a) | 0; h1 = (h1 + b) | 0; h2 = (h2 + c) | 0; h3 = (h3 + d) | 0;
      h4 = (h4 + e) | 0; h5 = (h5 + f) | 0; h6 = (h6 + g) | 0; h7 = (h7 + h) | 0;
    }

    var words = [h0, h1, h2, h3, h4, h5, h6, h7];
    var hex = "";
    for (var idx = 0; idx < words.length; idx++) {
      hex += ("00000000" + (words[idx] >>> 0).toString(16)).slice(-8);
    }
    return hex;
  }

  /* ---------- Canonical text & card_key contract ---------- */

  function canonicalText(rawOrTpl) {
    if (!rawOrTpl) return "";
    var frag = null;
    if (typeof rawOrTpl === "string") {
      var tmp = document.createElement("template");
      tmp.innerHTML = rawOrTpl;
      frag = tmp.content;
    } else if (rawOrTpl.content && typeof rawOrTpl.content.cloneNode === "function") {
      frag = rawOrTpl.content.cloneNode(true);
    } else if (typeof rawOrTpl.textContent === "string") {
      var tmp2 = document.createElement("template");
      tmp2.innerHTML = rawOrTpl.innerHTML || "";
      frag = tmp2.content;
    } else {
      return "";
    }
    var skipped = frag.querySelectorAll("script, style, noscript, template");
    for (var i = 0; i < skipped.length; i++) {
      if (skipped[i].parentNode) {
        skipped[i].parentNode.removeChild(skipped[i]);
      }
    }
    var text = frag.textContent || "";
    text = text.replace(SOUND_RE, "");
    text = text.replace(ZERO_WIDTH_RE, "");
    if (typeof text.normalize === "function") {
      text = text.normalize("NFC");
    }
    text = text.replace(WS_RE, " ").trim();
    return text;
  }

  function cardKey(rawOrTpl, ordinal) {
    var ord = Number(ordinal);
    if (!Number.isInteger(ord) || ord < 0) return null;
    var canon = canonicalText(rawOrTpl);
    return sha256Hex(KEY_VERSION + "\x1f" + ord + "\x1f" + canon).slice(0, KEY_HEX_LEN);
  }

  /* ---------- Platform & DOM helpers ---------- */

  function isAnkiMobileIOS() {
    var r = document.documentElement;
    var b = document.body;
    var cl = ((r && r.className) || "") + " " + ((b && b.className) || "");
    if (!/\b(?:iphone|ipad)\b/i.test(cl)) return false;
    if (/\bandroid\b/i.test(cl)) return false;
    if (typeof global.pycmd !== "undefined") return false;
    return true;
  }

  function getCardRoot() {
    var qa = document.getElementById("qa") || document.body;
    if (qa && qa.querySelector("#header-container") && qa.querySelector("#container-buttons")) {
      var textNodes = qa.querySelectorAll("#container-content #text");
      for (var i = 0; i < textNodes.length; i++) {
        var el = textNodes[i];
        if (!el.isConnected) continue;
        var cs = typeof global.getComputedStyle === "function" ? global.getComputedStyle(el) : null;
        if (el.getClientRects && el.getClientRects().length > 0 && (!cs || (cs.display !== "none" && cs.visibility !== "hidden"))) {
          return el;
        }
      }
      for (var j = 0; j < textNodes.length; j++) {
        if (textNodes[j].isConnected) return textNodes[j];
      }
    }
    return qa || document.body;
  }

  function detectOrdinal(root) {
    var scope = root || getCardRoot();
    if (scope && typeof scope.querySelector === "function") {
      var active = scope.querySelector(".cloze:not(.cloze-inactive)[data-ordinal]");
      if (active) {
        var n = parseInt(active.getAttribute("data-ordinal"), 10);
        if (Number.isInteger(n) && n >= 1) return n - 1;
      }
    }
    var qa = document.getElementById("qa");
    if (qa && qa !== scope) {
      var activeQa = qa.querySelector(".cloze:not(.cloze-inactive)[data-ordinal]");
      if (activeQa) {
        var n2 = parseInt(activeQa.getAttribute("data-ordinal"), 10);
        if (Number.isInteger(n2) && n2 >= 1) return n2 - 1;
      }
    }
    var bodyClass = (document.body && document.body.className) || "";
    var bm = /\bcard(\d+)\b/i.exec(bodyClass);
    if (bm) {
      var n3 = parseInt(bm[1], 10);
      if (Number.isInteger(n3) && n3 >= 1) return n3 - 1;
    }
    var clozeEl = document.getElementById("cloze");
    if (clozeEl) {
      var dc = clozeEl.getAttribute("data-card") || "";
      var dm = /Cloze(\d+)/i.exec(dc);
      if (dm) {
        var n4 = parseInt(dm[1], 10);
        if (Number.isInteger(n4) && n4 >= 1) return n4 - 1;
      }
    }
    return null;
  }

  function collectActiveClozes(root) {
    if (!root || typeof root.querySelectorAll !== "function") return [];
    var raw = root.querySelectorAll(".cloze:not(.cloze-inactive)");
    var out = [];
    for (var i = 0; i < raw.length; i++) {
      var el = raw[i];
      if (!el.isConnected) continue;
      if (typeof el.closest === "function" && el.closest(IGNORE_SELECTOR)) continue;
      out.push(el);
    }
    return out;
  }

  function isClozeHidden(el) {
    return Boolean(el && el.isConnected && el.querySelector(".cloze-hidden"));
  }

  function clampSpeed(v) {
    var num = Number(v);
    if (!isFinite(num)) return 1.0;
    num = Math.round(num * 10) / 10;
    if (num < SPEED_MIN) return SPEED_MIN;
    if (num > SPEED_MAX) return SPEED_MAX;
    return num;
  }

  /* ---------- Minimal Styles ---------- */

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    var style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent =
      ".sk-mp{position:fixed;right:12px;bottom:max(12px,env(safe-area-inset-bottom,12px));z-index:9999;" +
      "display:inline-flex;align-items:center;gap:4px;padding:4px 6px 4px 10px;border-radius:18px;" +
      "background:rgba(246,248,251,0.92);border:1px solid rgba(28,36,48,0.13);" +
      "box-shadow:0 2px 10px rgba(0,0,0,0.11);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);" +
      "color:#1c2430;font-family:-apple-system,BlinkMacSystemFont,'SF Pro Text',sans-serif;" +
      "user-select:none;-webkit-user-select:none;-webkit-tap-highlight-color:transparent;}" +
      ".sk-mp-wave{display:inline-flex;align-items:center;justify-content:center;gap:2px;width:18px;height:14px;margin-right:2px;}" +
      ".sk-mp-bar{display:block;width:2px;border-radius:1px;background:currentColor;}" +
      ".sk-mp-bar:nth-child(1){height:4px;}" +
      ".sk-mp-bar:nth-child(2){height:8px;}" +
      ".sk-mp-bar:nth-child(3){height:12px;}" +
      ".sk-mp-bar:nth-child(4){height:8px;}" +
      ".sk-mp-bar:nth-child(5){height:4px;}" +
      "@keyframes skMpWave{0%,100%{transform:scaleY(0.42);}50%{transform:scaleY(1.15);}}" +
      ".sk-mp.sk-playing .sk-mp-bar{animation:skMpWave 0.72s ease-in-out infinite;}" +
      ".sk-mp.sk-playing .sk-mp-bar:nth-child(2){animation-delay:0.12s;}" +
      ".sk-mp.sk-playing .sk-mp-bar:nth-child(3){animation-delay:0.24s;}" +
      ".sk-mp.sk-playing .sk-mp-bar:nth-child(4){animation-delay:0.36s;}" +
      ".sk-mp.sk-playing .sk-mp-bar:nth-child(5){animation-delay:0.48s;}" +
      ".sk-mp-btn{appearance:none;-webkit-appearance:none;border:0;margin:0;padding:0 8px;height:26px;border-radius:13px;" +
      "cursor:pointer;display:inline-flex;align-items:center;justify-content:center;color:inherit;background:transparent;" +
      "font:600 12px/1 -apple-system,BlinkMacSystemFont,'SF Pro Text',sans-serif;touch-action:manipulation;}" +
      ".sk-mp-btn:active{background:rgba(28,36,48,0.12);}" +
      ".nightMode .sk-mp,.night_mode .sk-mp{background:rgba(30,36,44,0.92);border-color:rgba(255,255,255,0.16);color:#edf2f7;}" +
      ".nightMode .sk-mp-btn:active,.night_mode .sk-mp-btn:active{background:rgba(255,255,255,0.14);}" +
      "@media (prefers-color-scheme:dark){" +
      ".sk-mp{background:rgba(30,36,44,0.92);border-color:rgba(255,255,255,0.16);color:#edf2f7;}" +
      ".sk-mp-btn:active{background:rgba(255,255,255,0.14);}" +
      "}";
    (document.head || document.documentElement).appendChild(style);
  }

  /* ---------- Singleton Player ---------- */

  if (global.SprechkartePlayer && typeof global.SprechkartePlayer.teardown === "function") {
    try {
      global.SprechkartePlayer.teardown();
    } catch (e) {}
  }

  var state = {
    mounted: false,
    gen: 0,
    playToken: 0,
    side: null,
    key: null,
    ordinal: null,
    entry: null,
    indexRef: null,
    oneByOne: false,
    clozeOnly: true,
    clozeEls: [],
    wasHidden: [],
    lastRevealedIndices: [],
    observer: null,
    audio: null,
    currentClip: null,
    queue: [],
    queuePos: 0,
    playing: false,
    autoplayBlocked: false,
    visible: false,
    speed: 1.0,
    autoplay: true,
    missingFiles: {},
    uiRoot: null
  };

  function getValidIndex() {
    var idx = global.SprechkarteIndex;
    if (!idx || idx.version !== 1 || !idx.cards || typeof idx.cards !== "object") {
      return null;
    }
    if (state.indexRef !== idx) {
      state.indexRef = idx;
      state.missingFiles = {};
    }
    return idx;
  }

  function validClip(name) {
    if (typeof name !== "string") return null;
    var trimmed = name.trim();
    if (!trimmed || state.missingFiles[trimmed]) return null;
    return trimmed;
  }

  function applyPlaybackRate(audio) {
    if (!audio) return;
    try {
      audio.defaultPlaybackRate = state.speed;
      audio.playbackRate = state.speed;
      if ("preservesPitch" in audio) audio.preservesPitch = true;
      if ("webkitPreservesPitch" in audio) audio.webkitPreservesPitch = true;
    } catch (e) {}
  }

  function ensureAudio() {
    if (state.audio) return state.audio;
    var audio = new Audio();
    audio.preload = "none";
    state.audio = audio;
    return audio;
  }

  function stopPlayback() {
    state.playToken += 1;
    state.playing = false;
    state.autoplayBlocked = false;
    state.currentClip = null;
    state.queue = [];
    state.queuePos = 0;
    if (state.audio) {
      try {
        state.audio.pause();
      } catch (e) {}
      try {
        state.audio.currentTime = 0;
      } catch (e) {}
      try {
        state.audio.removeAttribute("src");
        if (typeof state.audio.load === "function") {
          state.audio.load();
        }
      } catch (e) {}
    }
    updateUI();
  }

  function clipsForClozeOnly(indices, hiddenFlags) {
    var entry = state.entry;
    if (!entry) return [];
    var parts = Array.isArray(entry.parts) ? entry.parts : [];
    var clips = [];
    for (var i = 0; i < indices.length; i++) {
      var idx = indices[i];
      if (idx >= 0 && idx < parts.length) {
        var c = validClip(parts[idx]);
        if (c) clips.push(c);
      }
    }
    if (clips.length === 0 && hiddenFlags.length > 0 && hiddenFlags.every(function (h) { return !h; })) {
      var hasAnyPart = parts.some(function (p) { return typeof p === "string" && p.trim().length > 0; });
      if (!hasAnyPart) {
        var full = validClip(entry.a);
        if (full) clips.push(full);
      }
    }
    return clips;
  }

  function computeSafeClips() {
    var entry = state.entry;
    if (!entry) return [];
    if (state.side === "q") {
      var q = validClip(entry.q);
      return q ? [q] : [];
    }
    // Answer side: NEVER fall back to entry.q.
    if (!state.oneByOne) {
      var a = validClip(entry.a);
      return a ? [a] : [];
    }
    var nowHidden = state.clozeEls.map(isClozeHidden);
    if (nowHidden.every(Boolean)) {
      // No clozes revealed yet: no safe audio available.
      return [];
    }
    if (state.clozeOnly || nowHidden.some(Boolean)) {
      var chosen = state.lastRevealedIndices.filter(function (i) {
        return i >= 0 && i < nowHidden.length && !nowHidden[i];
      });
      if (chosen.length === 0) {
        for (var i = 0; i < nowHidden.length; i++) {
          if (!nowHidden[i]) chosen.push(i);
        }
      }
      return clipsForClozeOnly(chosen, nowHidden);
    }
    var full = validClip(entry.a);
    return full ? [full] : [];
  }

  function refreshVisibility() {
    if (!state.mounted) return;
    var safeClips = computeSafeClips();
    if (safeClips.length === 0) {
      removeUI();
      state.visible = false;
      return;
    }
    if (!state.uiRoot) {
      renderUI();
    }
    state.visible = true;
    updateUI();
  }

  function playCurrentInQueue(token, gen) {
    if (token !== state.playToken || gen !== state.gen) return;
    while (state.queuePos < state.queue.length && !validClip(state.queue[state.queuePos])) {
      state.queuePos += 1;
    }
    if (state.queuePos >= state.queue.length) {
      state.playing = false;
      state.currentClip = null;
      refreshVisibility();
      return;
    }

    var file = state.queue[state.queuePos];
    var audio = ensureAudio();
    state.currentClip = file;
    state.playing = true;
    state.autoplayBlocked = false;
    refreshVisibility();

    audio.onloadedmetadata = function () {
      if (token !== state.playToken || gen !== state.gen) return;
      applyPlaybackRate(audio);
    };
    audio.onplaying = function () {
      if (token !== state.playToken || gen !== state.gen) return;
      applyPlaybackRate(audio);
      state.playing = true;
      state.autoplayBlocked = false;
      updateUI();
    };
    audio.onpause = function () {
      if (token !== state.playToken || gen !== state.gen) return;
      if (audio.ended) return;
      state.playing = false;
      updateUI();
    };
    audio.onended = function () {
      if (token !== state.playToken || gen !== state.gen) return;
      state.queuePos += 1;
      playCurrentInQueue(token, gen);
    };
    audio.onerror = function () {
      if (token !== state.playToken || gen !== state.gen) return;
      state.missingFiles[file] = true;
      state.queuePos += 1;
      playCurrentInQueue(token, gen);
    };

    try {
      audio.pause();
    } catch (e) {}
    audio.src = file;
    applyPlaybackRate(audio);
    try {
      audio.currentTime = 0;
    } catch (e) {}

    try {
      var promise = audio.play();
      if (promise && typeof promise.then === "function") {
        promise.then(
          function () {
            if (token !== state.playToken || gen !== state.gen) return;
            applyPlaybackRate(audio);
            state.playing = true;
            state.autoplayBlocked = false;
            updateUI();
          },
          function (err) {
            if (token !== state.playToken || gen !== state.gen) return;
            var name = err && err.name ? String(err.name) : "";
            if (name === "AbortError") return;
            if (name === "NotAllowedError") {
              state.playing = false;
              state.autoplayBlocked = true;
              updateUI();
              return;
            }
            state.missingFiles[file] = true;
            state.queuePos += 1;
            playCurrentInQueue(token, gen);
          }
        );
      }
    } catch (err2) {
      if (token !== state.playToken || gen !== state.gen) return;
      if (err2 && err2.name === "NotAllowedError") {
        state.playing = false;
        state.autoplayBlocked = true;
        updateUI();
      } else {
        state.missingFiles[file] = true;
        state.queuePos += 1;
        playCurrentInQueue(token, gen);
      }
    }
  }

  function playQueue(files) {
    var clean = [];
    for (var i = 0; i < files.length; i++) {
      var c = validClip(files[i]);
      if (c) clean.push(c);
    }
    if (clean.length === 0) {
      refreshVisibility();
      return false;
    }
    state.playToken += 1;
    var token = state.playToken;
    var gen = state.gen;
    state.queue = clean;
    state.queuePos = 0;
    playCurrentInQueue(token, gen);
    return true;
  }

  function replaySafe() {
    var clips = computeSafeClips();
    if (clips.length === 0) {
      stopPlayback();
      refreshVisibility();
      return;
    }
    playQueue(clips);
  }

  /* ---------- One-by-One MutationObserver ---------- */

  function onOneByOneMutation(gen) {
    if (!state.mounted || gen !== state.gen || !state.oneByOne) return;
    var nowHidden = state.clozeEls.map(isClozeHidden);
    var newlyRevealed = [];
    var newlyHidden = false;
    for (var i = 0; i < state.clozeEls.length; i++) {
      if (state.wasHidden[i] && !nowHidden[i]) {
        newlyRevealed.push(i);
      } else if (!state.wasHidden[i] && nowHidden[i]) {
        newlyHidden = true;
      }
    }
    state.wasHidden = nowHidden;

    if (newlyHidden) {
      stopPlayback();
      state.lastRevealedIndices = state.lastRevealedIndices.filter(function (idx) {
        return idx >= 0 && idx < nowHidden.length && !nowHidden[idx];
      });
    }

    if (newlyRevealed.length === 0) {
      refreshVisibility();
      return;
    }

    state.lastRevealedIndices = newlyRevealed.slice();
    var clips = computeSafeClips();
    refreshVisibility();
    if (clips.length && state.autoplay) playQueue(clips);
    else stopPlayback();
  }

  /* ---------- Minimal Controls: Waveform + Nochmal / Stopp ---------- */

  function stopBubble(ev) {
    if (ev && typeof ev.stopPropagation === "function") {
      ev.stopPropagation();
    }
  }

  function removeUI() {
    if (state.uiRoot && state.uiRoot.parentNode) {
      state.uiRoot.parentNode.removeChild(state.uiRoot);
    }
    var stale = document.getElementById(ROOT_ID);
    if (stale && stale.parentNode) {
      stale.parentNode.removeChild(stale);
    }
    state.uiRoot = null;
  }

  function renderUI() {
    ensureStyle();
    removeUI();

    var root = document.createElement("div");
    root.id = ROOT_ID;
    root.className = "sk-mp tappable";
    root.setAttribute("data-no-speech", "true");
    root.addEventListener("click", stopBubble, false);

    var wave = document.createElement("span");
    wave.className = "sk-mp-wave";
    wave.setAttribute("aria-hidden", "true");
    for (var i = 0; i < 5; i++) {
      var bar = document.createElement("span");
      bar.className = "sk-mp-bar";
      wave.appendChild(bar);
    }

    var replayBtn = document.createElement("button");
    replayBtn.type = "button";
    replayBtn.className = "sk-mp-btn tappable";
    replayBtn.setAttribute("data-sk-action", "replay");
    replayBtn.setAttribute("data-no-speech", "true");
    replayBtn.setAttribute("aria-label", "Nochmal abspielen");
    replayBtn.textContent = "Nochmal";
    replayBtn.addEventListener("click", function (ev) {
      stopBubble(ev);
      replaySafe();
    });

    var stopBtn = document.createElement("button");
    stopBtn.type = "button";
    stopBtn.className = "sk-mp-btn tappable";
    stopBtn.setAttribute("data-sk-action", "stop");
    stopBtn.setAttribute("data-no-speech", "true");
    stopBtn.setAttribute("aria-label", "Stopp");
    stopBtn.textContent = "Stopp";
    stopBtn.addEventListener("click", function (ev) {
      stopBubble(ev);
      stopPlayback();
    });

    root.appendChild(wave);
    root.appendChild(replayBtn);
    root.appendChild(stopBtn);
    (document.body || document.documentElement).appendChild(root);
    state.uiRoot = root;
    updateUI();
  }

  function updateUI() {
    var root = state.uiRoot;
    if (!root) return;
    root.classList.toggle("sk-playing", Boolean(state.playing));
  }

  /* ---------- Lifecycle ---------- */

  function teardown() {
    state.gen += 1;
    state.mounted = false;
    state.visible = false;
    if (state.observer) {
      try {
        state.observer.disconnect();
      } catch (e) {}
      state.observer = null;
    }
    stopPlayback();
    removeUI();
    state.side = null;
    state.key = null;
    state.ordinal = null;
    state.entry = null;
    state.oneByOne = false;
    state.clozeEls = [];
    state.wasHidden = [];
    state.lastRevealedIndices = [];
  }

  function mount(ctx) {
    teardown();
    if (!isAnkiMobileIOS()) return false;
    var idx = getValidIndex();
    if (!idx) return false;

    var side = ctx && ctx.side === "a" ? "a" : "q";
    var tpl = (ctx && ctx.tpl) || document.getElementById("sk-text-src");
    var root = getCardRoot();
    var ord = detectOrdinal(root);
    if (ord === null) return false;

    var key = cardKey(tpl, ord);
    if (!key || !Object.prototype.hasOwnProperty.call(idx.cards, key)) return false;
    var entry = idx.cards[key];
    if (!entry || typeof entry !== "object") return false;

    // Desktop generation settings only (no session overrides).
    state.speed = clampSpeed(idx.speed !== undefined ? idx.speed : 1.0);
    state.autoplay = idx.autoplay !== false;
    state.clozeOnly = idx.clozeOnly !== false;

    var clozeEls = side === "a" ? collectActiveClozes(root) : [];
    var hiddenFlags = clozeEls.map(isClozeHidden);
    var oneByOne = side === "a" && hiddenFlags.some(Boolean);

    state.gen += 1;
    var myGen = state.gen;
    state.mounted = true;
    state.side = side;
    state.key = key;
    state.ordinal = ord;
    state.entry = entry;
    state.oneByOne = oneByOne;
    state.clozeEls = clozeEls;
    state.wasHidden = hiddenFlags;
    state.lastRevealedIndices = [];

    if (side === "q") {
      var qClips = computeSafeClips();
      if (qClips.length === 0) {
        teardown();
        return false;
      }
      refreshVisibility();
      if (state.autoplay) {
        playQueue(qClips);
      }
      return true;
    }

    if (!oneByOne) {
      var aClips = computeSafeClips();
      if (aClips.length === 0) {
        teardown();
        return false;
      }
      refreshVisibility();
      if (state.autoplay) {
        playQueue(aClips);
      }
      return true;
    }

    // One-by-One back: controls remain hidden until safe audio becomes available on reveal.
    if (typeof MutationObserver === "function" && root) {
      var observer = new MutationObserver(function () {
        onOneByOneMutation(myGen);
      });
      observer.observe(root, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["class", "style", "hidden"]
      });
      state.observer = observer;
    }
    return true;
  }

  function getState() {
    return {
      mounted: state.mounted,
      visible: state.visible,
      gen: state.gen,
      side: state.side,
      key: state.key,
      ordinal: state.ordinal,
      oneByOne: state.oneByOne,
      clozeOnly: state.clozeOnly,
      playing: state.playing,
      autoplayBlocked: state.autoplayBlocked,
      speed: state.speed,
      autoplay: state.autoplay,
      currentClip: state.currentClip,
      queue: state.queue.slice(),
      missing: Object.keys(state.missingFiles)
    };
  }

  global.SprechkartePlayer = {
    version: 1,
    mount: mount,
    teardown: teardown,
    canonicalText: canonicalText,
    cardKey: cardKey,
    detectOrdinal: detectOrdinal,
    isAnkiMobileIOS: isAnkiMobileIOS,
    getState: getState
  };
})(window);
