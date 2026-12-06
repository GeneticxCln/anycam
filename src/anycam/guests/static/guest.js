"use strict";
// AnyCam Remote Guest browser client:
// - Pre-join green room (name, camera/mic device picker, live preview + mic meter)
// - Waiting-room admission via HTTPS SSE (Bearer token in Authorization header)
// - Bidirectional WebRTC (sendrecv video + audio, STUN/TURN, Trickle ICE, auto ICE restart)

const $ = (id) => document.getElementById(id);

const ui = {
  brandDot: $("brand-dot"),
  statusPill: $("status-pill"),
  errorView: $("error-view"),
  errorTitle: $("error-title"),
  errorMessage: $("error-message"),
  errorRetryBtn: $("error-retry-btn"),
  lobbyView: $("lobby-view"),
  lobbyVideo: $("lobby-video"),
  lobbyVideoOff: $("lobby-video-off"),
  micMeterBar: $("mic-meter-bar"),
  lobbyCamBtn: $("lobby-cam-btn"),
  lobbyMicBtn: $("lobby-mic-btn"),
  lobbyRetryMediaBtn: $("lobby-retry-media-btn"),
  mediaErrorBox: $("media-error-box"),
  guestName: $("guest-name"),
  camSelect: $("cam-select"),
  micSelect: $("mic-select"),
  qualitySelect: $("quality-select"),
  joinErrorBox: $("join-error-box"),
  joinBtn: $("join-btn"),
  waitingView: $("waiting-view"),
  waitingVideo: $("waiting-video"),
  waitingSubtitle: $("waiting-subtitle"),
  cancelWaitBtn: $("cancel-wait-btn"),
  stageView: $("stage-view"),
  hostVideo: $("host-video"),
  hostVideoPlaceholder: $("host-video-placeholder"),
  hostPlaceholderText: $("host-placeholder-text"),
  unmuteHostBtn: $("unmute-host-btn"),
  selfPipVideo: $("self-pip-video"),
  pipLabel: $("pip-label"),
  stageMicBtn: $("stage-mic-btn"),
  stageCamBtn: $("stage-cam-btn"),
  stageDevicesBtn: $("stage-devices-btn"),
  stageDevicesPanel: $("stage-devices-panel"),
  stageCamSelect: $("stage-cam-select"),
  stageMicSelect: $("stage-mic-select"),
  stageQualitySelect: $("stage-quality-select"),
  connMeta: $("conn-meta"),
  reconnectBtn: $("reconnect-btn"),
  leaveBtn: $("leave-btn"),
  badgeHostMutedAudio: $("badge-host-muted-audio"),
  badgeHostMutedVideo: $("badge-host-muted-video"),
};

let inviteToken = "";
let guestId = "";
let credential = "";
let localStream = null;
let remoteStream = null;
let pc = null;
let iceServers = [];
let iceTransportPolicy = "all";
let pendingRemoteIce = [];
let remoteDescSet = false;
let sseAbort = null;
let sseLastId = 0;
let sseReconnectTimer = null;
let sseRetries = 0;
let iceRestartTimer = null;
let iceRestartAttempts = 0;
let waitingPreviewTimer = null;
let camEnabled = true;
let micEnabled = true;
let audioCtx = null;
let meterRaf = 0;
let sessionActive = false;
let callStarted = false;
let hostControls = {
  host_video_muted: false,
  host_audio_muted: false,
  send_host_video: true,
  send_host_audio: true,
};

// ----------------------------------------------------------------- helpers
function setStatus(text, kind) {
  ui.statusPill.textContent = text;
  ui.statusPill.className = "status-pill" + (kind ? " " + kind : "");
  ui.brandDot.className = "brand-dot" + (kind ? " " + kind : "");
}

function showView(name) {
  ui.errorView.hidden = name !== "error";
  ui.lobbyView.hidden = name !== "lobby";
  ui.waitingView.hidden = name !== "waiting";
  ui.stageView.hidden = name !== "stage";
}

function showError(title, message, { allowRetry = false } = {}) {
  ui.errorTitle.textContent = title;
  ui.errorMessage.textContent = message;
  ui.errorRetryBtn.hidden = !allowRetry;
  setStatus("Disconnected", "error");
  showView("error");
}

function authHeaders() {
  return {
    Authorization: "Bearer " + credential,
    "Content-Type": "application/json",
  };
}

function readInviteToken() {
  const hash = window.location.hash || "";
  const match = /(?:^#|&)invite=([^&]+)/.exec(hash);
  if (match && match[1]) {
    try {
      const tok = decodeURIComponent(match[1]);
      // Scrub token from address bar so screen shares / history don't expose it.
      if (window.history && window.history.replaceState) {
        window.history.replaceState(null, "", window.location.pathname);
      }
      return tok;
    } catch {
      return match[1];
    }
  }
  const params = new URLSearchParams(window.location.search);
  return params.get("invite") || "";
}

function updateToggleButtons() {
  for (const btn of [ui.lobbyCamBtn, ui.stageCamBtn]) {
    btn.textContent = camEnabled ? "Camera On" : "Camera Off";
    btn.className = "btn toggle " + (camEnabled ? "active" : "off");
  }
  for (const btn of [ui.lobbyMicBtn, ui.stageMicBtn]) {
    btn.textContent = micEnabled ? "Mic On" : "Mic Muted";
    btn.className = "btn toggle " + (micEnabled ? "active" : "off");
  }
  const hasVideoTrack = Boolean(localStream && localStream.getVideoTracks().length > 0);
  ui.lobbyVideoOff.hidden = camEnabled && hasVideoTrack;
  ui.pipLabel.textContent = camEnabled ? (ui.guestName.value.trim() || "You") : "Camera Off";
}

function applyHostControlBadges() {
  ui.badgeHostMutedAudio.hidden = !hostControls.host_audio_muted;
  ui.badgeHostMutedVideo.hidden = !hostControls.host_video_muted;
  if (!hostControls.send_host_video) {
    ui.hostPlaceholderText.textContent = "Host paused their camera";
    ui.hostVideoPlaceholder.hidden = false;
  } else if (remoteStream && remoteStream.getVideoTracks().length > 0) {
    ui.hostVideoPlaceholder.hidden = true;
  }
}

// ----------------------------------------------------------- local media
function stopMeter() {
  if (meterRaf) {
    cancelAnimationFrame(meterRaf);
    meterRaf = 0;
  }
  if (audioCtx) {
    audioCtx.close().catch(() => {});
    audioCtx = null;
  }
  ui.micMeterBar.style.width = "0%";
}

function startMicMeter(stream) {
  stopMeter();
  const tracks = stream ? stream.getAudioTracks() : [];
  if (!tracks.length) return;
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return;
  try {
    audioCtx = new Ctx();
    const src = audioCtx.createMediaStreamSource(new MediaStream([tracks[0]]));
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 256;
    src.connect(analyser);
    const buf = new Uint8Array(analyser.frequencyBinCount);
    const tick = () => {
      if (!audioCtx) return;
      if (!micEnabled) {
        ui.micMeterBar.style.width = "0%";
      } else {
        analyser.getByteTimeDomainData(buf);
        let peak = 0;
        for (let i = 0; i < buf.length; i++) {
          const v = Math.abs(buf[i] - 128) / 128;
          if (v > peak) peak = v;
        }
        ui.micMeterBar.style.width = Math.min(100, Math.round(peak * 220)) + "%";
      }
      meterRaf = requestAnimationFrame(tick);
    };
    tick();
  } catch {
    // Non-fatal: meter is purely cosmetic.
  }
}

function stopLocalStream() {
  stopMeter();
  if (localStream) {
    localStream.getTracks().forEach((t) => t.stop());
    localStream = null;
  }
  ui.lobbyVideo.srcObject = null;
  ui.waitingVideo.srcObject = null;
  ui.selfPipVideo.srcObject = null;
}

function describeMediaError(err) {
  const name = (err && err.name) || "";
  if (!window.isSecureContext) {
    return "Browser requires HTTPS to access camera and microphone. Open the invitation via an https:// link.";
  }
  if (name === "NotAllowedError" || name === "PermissionDeniedError") {
    return "Camera/microphone permission was denied. Allow access in your browser's address bar and click Retry Devices.";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "No camera or microphone was detected on this device.";
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return "Your camera or microphone is currently in use by another application.";
  }
  return "Could not open camera/microphone: " + (err && err.message ? err.message : String(err));
}

async function populateDeviceSelectors() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return;
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const prevCam = ui.camSelect.value;
    const prevMic = ui.micSelect.value;
    for (const sel of [ui.camSelect, ui.stageCamSelect]) {
      if (sel) sel.innerHTML = "";
    }
    for (const sel of [ui.micSelect, ui.stageMicSelect]) {
      if (sel) sel.innerHTML = "";
    }
    let camIdx = 1;
    let micIdx = 1;
    for (const dev of devices) {
      if (dev.kind === "videoinput") {
        const label = dev.label || ("Camera " + camIdx++);
        for (const sel of [ui.camSelect, ui.stageCamSelect]) {
          if (!sel) continue;
          const opt = document.createElement("option");
          opt.value = dev.deviceId;
          opt.textContent = label;
          sel.appendChild(opt);
        }
      } else if (dev.kind === "audioinput") {
        const label = dev.label || ("Microphone " + micIdx++);
        for (const sel of [ui.micSelect, ui.stageMicSelect]) {
          if (!sel) continue;
          const opt = document.createElement("option");
          opt.value = dev.deviceId;
          opt.textContent = label;
          sel.appendChild(opt);
        }
      }
    }
    const activeV = localStream && localStream.getVideoTracks()[0];
    const activeA = localStream && localStream.getAudioTracks()[0];
    const targetCam = (activeV && activeV.getSettings && activeV.getSettings().deviceId) || prevCam;
    const targetMic = (activeA && activeA.getSettings && activeA.getSettings().deviceId) || prevMic;
    for (const sel of [ui.camSelect, ui.stageCamSelect]) {
      if (sel && targetCam) sel.value = targetCam;
    }
    for (const sel of [ui.micSelect, ui.stageMicSelect]) {
      if (sel && targetMic) sel.value = targetMic;
    }
    if (ui.stageQualitySelect) {
      ui.stageQualitySelect.value = ui.qualitySelect.value;
    }
  } catch {
    // Ignore device enumeration errors.
  }
}

let openMediaSeq = 0;

async function openLocalMedia() {
  const seq = ++openMediaSeq;
  ui.mediaErrorBox.hidden = true;
  ui.lobbyRetryMediaBtn.hidden = true;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    ui.mediaErrorBox.textContent = describeMediaError(new Error("getUserMedia unavailable"));
    ui.mediaErrorBox.hidden = false;
    ui.lobbyRetryMediaBtn.hidden = false;
    return false;
  }

  const height = Number(ui.qualitySelect.value || 720);
  const width = height === 1080 ? 1920 : height === 480 ? 854 : 1280;
  const videoConstraint = {
    width: { ideal: width },
    height: { ideal: height },
    frameRate: { ideal: 30, max: 30 },
  };
  if (ui.camSelect.value) {
    videoConstraint.deviceId = { exact: ui.camSelect.value };
  }
  const audioConstraint = {
    echoCancellation: true,
    noiseSuppression: true,
    autoGainControl: true,
  };
  if (ui.micSelect.value) {
    audioConstraint.deviceId = { exact: ui.micSelect.value };
  }

  stopLocalStream();
  let stream = null;
  let notice = "";
  let nextMic = micEnabled;
  let nextCam = camEnabled;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      video: videoConstraint,
      audio: audioConstraint,
    });
  } catch (err) {
    if (seq !== openMediaSeq) return false;
    // Fallback: try video-only if mic failed, or audio-only if camera failed.
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: videoConstraint, audio: false });
      nextMic = false;
      notice = "Microphone unavailable — continuing with camera only. (" + describeMediaError(err) + ")";
    } catch {
      if (seq !== openMediaSeq) return false;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ video: false, audio: audioConstraint });
        nextCam = false;
        notice = "Camera unavailable — continuing with microphone only. (" + describeMediaError(err) + ")";
      } catch (err2) {
        if (seq !== openMediaSeq) return false;
        ui.mediaErrorBox.textContent = describeMediaError(err2);
        ui.mediaErrorBox.hidden = false;
        ui.lobbyRetryMediaBtn.hidden = false;
        updateToggleButtons();
        return false;
      }
    }
  }
  if (seq !== openMediaSeq) {
    if (stream) {
      for (const t of stream.getTracks()) {
        try { t.stop(); } catch { /* ignore */ }
      }
    }
    return false;
  }
  localStream = stream;
  micEnabled = nextMic;
  camEnabled = nextCam;
  if (notice) {
    ui.mediaErrorBox.textContent = notice;
    ui.mediaErrorBox.hidden = false;
  }

  for (const t of localStream.getVideoTracks()) {
    t.enabled = camEnabled;
    t.onended = () => {
      if (!sessionActive) return;
      ui.mediaErrorBox.textContent = "Your camera disconnected. Reconnect it and click Retry Devices or Reconnect.";
      ui.mediaErrorBox.hidden = false;
      setStatus("Camera lost", "warn");
      notifyMediaState();
    };
  }
  for (const t of localStream.getAudioTracks()) {
    t.enabled = micEnabled;
    t.onended = () => {
      if (!sessionActive) return;
      setStatus("Microphone lost", "warn");
      notifyMediaState();
    };
  }

  // If already in a live WebRTC session, swap tracks seamlessly with replaceTrack()!
  if (pc && pc.getSenders) {
    const newV = localStream.getVideoTracks()[0] || null;
    const newA = localStream.getAudioTracks()[0] || null;
    for (const sender of pc.getSenders()) {
      if (sender.track && sender.track.kind === "video" && newV) {
        sender.replaceTrack(newV).catch(() => {});
      } else if (sender.track && sender.track.kind === "audio" && newA) {
        sender.replaceTrack(newA).catch(() => {});
      }
    }
  }

  ui.lobbyVideo.srcObject = localStream;
  ui.waitingVideo.srcObject = localStream;
  ui.selfPipVideo.srcObject = localStream;
  startMicMeter(localStream);
  await populateDeviceSelectors();
  updateToggleButtons();
  return true;
}

function capturePreviewJpeg() {
  const video = ui.lobbyVideo;
  if (!video || !video.videoWidth || !video.videoHeight || !camEnabled) return "";
  try {
    const canvas = document.createElement("canvas");
    canvas.width = 320;
    canvas.height = 180;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/jpeg", 0.65);
  } catch {
    return "";
  }
}

async function notifyMediaState() {
  if (!credential || !sessionActive) return;
  try {
    await fetch("/api/guest/media", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ video: camEnabled, audio: micEnabled }),
    });
  } catch {
    // Non-fatal.
  }
}

function toggleCamera() {
  camEnabled = !camEnabled;
  if (localStream) {
    localStream.getVideoTracks().forEach((t) => { t.enabled = camEnabled; });
  }
  updateToggleButtons();
  notifyMediaState();
}

function toggleMic() {
  micEnabled = !micEnabled;
  if (localStream) {
    localStream.getAudioTracks().forEach((t) => { t.enabled = micEnabled; });
  }
  updateToggleButtons();
  notifyMediaState();
}

// ------------------------------------------------------------- signaling
async function joinSession() {
  ui.joinErrorBox.hidden = true;
  const name = ui.guestName.value.trim() || "Guest";
  try {
    localStorage.setItem("anycam-guest-name", name);
  } catch { /* ignore */ }

  ui.joinBtn.disabled = true;
  setStatus("Joining…", "warn");
  try {
    const resp = await fetch("/api/guest/join", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        token: inviteToken,
        name,
        video: camEnabled,
        audio: micEnabled,
        preview_jpeg: capturePreviewJpeg(),
      }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || "Could not join session (" + resp.status + ")");
    }
    guestId = data.guest_id;
    credential = data.credential;
    sessionActive = true;
    ui.waitingSubtitle.textContent = "Joined as " + data.name + ". Waiting for host approval…";
    setStatus("Waiting for host", "warn");
    showView("waiting");
    startWaitingPreviewRefresh();
    startEventStream();
  } catch (err) {
    ui.joinErrorBox.textContent = err.message || String(err);
    ui.joinErrorBox.hidden = false;
    setStatus("Ready", "");
  } finally {
    ui.joinBtn.disabled = false;
  }
}

function stopWaitingPreviewRefresh() {
  if (waitingPreviewTimer) {
    clearInterval(waitingPreviewTimer);
    waitingPreviewTimer = null;
  }
}

function startWaitingPreviewRefresh() {
  stopWaitingPreviewRefresh();
  waitingPreviewTimer = setInterval(() => {
    if (!sessionActive || callStarted || !credential) {
      stopWaitingPreviewRefresh();
      return;
    }
    const snap = capturePreviewJpeg();
    if (!snap) return;
    fetch("/api/guest/media", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ video: camEnabled, audio: micEnabled, preview_jpeg: snap }),
    }).catch(() => {});
  }, 4000);
}

function stopEventStream() {
  if (sseReconnectTimer) {
    clearTimeout(sseReconnectTimer);
    sseReconnectTimer = null;
  }
  if (sseAbort) {
    sseAbort.abort();
    sseAbort = null;
  }
}

async function startEventStream() {
  stopEventStream();
  if (!sessionActive || !credential) return;
  const controller = new AbortController();
  sseAbort = controller;
  try {
    const headers = { Authorization: "Bearer " + credential };
    if (sseLastId > 0) headers["Last-Event-ID"] = String(sseLastId);
    const resp = await fetch("/api/guest/events", {
      method: "GET",
      headers,
      signal: controller.signal,
    });
    if (resp.status === 401 || resp.status === 403) {
      endSessionLocally("Session ended", "Your session is no longer active.");
      return;
    }
    if (!resp.ok || !resp.body) {
      throw new Error("Signaling stream failed (" + resp.status + ")");
    }
    sseRetries = 0;
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let eventName = "message";
    let eventId = 0;
    let dataLines = [];

    while (sessionActive) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buffer.indexOf("\n")) !== -1) {
        const line = buffer.slice(0, idx).replace(/\r$/, "");
        buffer = buffer.slice(idx + 1);
        if (line === "") {
          if (dataLines.length > 0) {
            if (eventId > 0) sseLastId = Math.max(sseLastId, eventId);
            const raw = dataLines.join("\n");
            let payload = {};
            try { payload = JSON.parse(raw); } catch { /* ignore */ }
            handleServerEvent(eventName, payload);
          }
          eventName = "message";
          eventId = 0;
          dataLines = [];
        } else if (line.startsWith("event:")) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith("id:")) {
          eventId = parseInt(line.slice(3).trim(), 10) || 0;
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trim());
        }
      }
    }
  } catch (err) {
    if (err && err.name === "AbortError") return;
  }
  if (sessionActive) {
    // Reconnect signaling with bounded exponential backoff (1s -> 2s -> 4s -> 8s)
    sseRetries += 1;
    const delayMs = Math.min(8000, 1000 * Math.pow(2, Math.min(3, sseRetries - 1)));
    setStatus("Signaling reconnecting…", "warn");
    sseReconnectTimer = setTimeout(() => { startEventStream(); }, delayMs);
  }
}

function handleServerEvent(eventName, payload) {
  if (eventName === "snapshot") {
    hostControls = {
      host_video_muted: Boolean(payload.host_video_muted),
      host_audio_muted: Boolean(payload.host_audio_muted),
      send_host_video: payload.send_host_video !== false,
      send_host_audio: payload.send_host_audio !== false,
    };
    applyHostControlBadges();
    if (Array.isArray(payload.ice_servers) && payload.ice_servers.length > 0) {
      iceServers = payload.ice_servers;
    }
    if (payload.ice_transport_policy === "relay" || payload.ice_transport_policy === "all") {
      iceTransportPolicy = payload.ice_transport_policy;
    }
    if ((payload.state === "accepted" || payload.state === "connecting" || payload.state === "live" || payload.state === "reconnecting") && !callStarted) {
      startWebRTC(payload.state === "reconnecting");
    } else if (payload.state === "rejected") {
      endSessionLocally("Request declined", "The host declined your join request.");
    } else if (payload.state === "disconnected") {
      endSessionLocally("Session ended", "You were disconnected from the studio.");
    }
  } else if (eventName === "accepted") {
    stopWaitingPreviewRefresh();
    if (Array.isArray(payload.ice_servers)) iceServers = payload.ice_servers;
    if (payload.ice_transport_policy === "relay" || payload.ice_transport_policy === "all") {
      iceTransportPolicy = payload.ice_transport_policy;
    }
    if (typeof payload.send_host_video === "boolean") hostControls.send_host_video = payload.send_host_video;
    if (typeof payload.send_host_audio === "boolean") hostControls.send_host_audio = payload.send_host_audio;
    applyHostControlBadges();
    if (!callStarted) {
      startWebRTC(false);
    }
  } else if (eventName === "reconnect") {
    if (sessionActive) {
      setStatus("Reconnecting…", "warn");
      scheduleIceRestart(500);
    }
  } else if (eventName === "rejected") {
    endSessionLocally("Request declined", payload.reason || "The host declined your join request.");
  } else if (eventName === "disconnected") {
    endSessionLocally("Session ended", payload.reason || "The host disconnected you.");
  } else if (eventName === "controls") {
    hostControls = Object.assign(hostControls, payload);
    applyHostControlBadges();
  } else if (eventName === "ice") {
    applyRemoteIce(payload);
  }
}

// ---------------------------------------------------------------- WebRTC
function closePeer() {
  if (iceRestartTimer) {
    clearTimeout(iceRestartTimer);
    iceRestartTimer = null;
  }
  pendingRemoteIce = [];
  remoteDescSet = false;
  if (pc) {
    try { pc.onicecandidate = null; pc.ontrack = null; pc.oniceconnectionstatechange = null; pc.onconnectionstatechange = null; } catch { /* ignore */ }
    try { pc.close(); } catch { /* ignore */ }
    pc = null;
  }
  remoteStream = null;
  ui.hostVideo.srcObject = null;
}

async function applyRemoteIce(cand) {
  if (!cand || !cand.candidate) return;
  if (!pc || !remoteDescSet) {
    pendingRemoteIce.push(cand);
    return;
  }
  try {
    await pc.addIceCandidate(new RTCIceCandidate({
      candidate: cand.candidate,
      sdpMLineIndex: cand.sdpMLineIndex ?? 0,
    }));
  } catch {
    // Ignore late/stale candidates during renegotiation.
  }
}

async function startWebRTC(isRestart) {
  if (!sessionActive) return;
  callStarted = true;
  closePeer();
  showView("stage");
  setStatus(isRestart ? "Reconnecting…" : "Connecting…", "warn");
  ui.connMeta.textContent = isRestart ? "ICE: restarting" : "ICE: connecting";
  ui.hostPlaceholderText.textContent = isRestart ? "Reconnecting to host…" : "Connecting to host camera…";
  ui.hostVideoPlaceholder.hidden = false;

  const rtcCfg = { iceServers: iceServers || [] };
  if (iceTransportPolicy === "relay" && (iceServers || []).some((s) =>
      (Array.isArray(s.urls) ? s.urls : [s.urls]).some((u) => String(u || "").startsWith("turn")))) {
    rtcCfg.iceTransportPolicy = "relay";
  }
  const peer = new RTCPeerConnection(rtcCfg);
  pc = peer;
  remoteStream = new MediaStream();
  ui.hostVideo.srcObject = remoteStream;

  // Ensure bidirectional video + audio transceivers exist even if guest starts without cam/mic.
  const vTrack = localStream ? localStream.getVideoTracks()[0] : null;
  const aTrack = localStream ? localStream.getAudioTracks()[0] : null;
  if (vTrack) {
    peer.addTransceiver(vTrack, { direction: "sendrecv", streams: [localStream] });
  } else {
    peer.addTransceiver("video", { direction: "recvonly" });
  }
  if (aTrack) {
    peer.addTransceiver(aTrack, { direction: "sendrecv", streams: [localStream] });
  } else {
    peer.addTransceiver("audio", { direction: "recvonly" });
  }

  peer.ontrack = (ev) => {
    if (!remoteStream) remoteStream = new MediaStream();
    if (!remoteStream.getTracks().some((t) => t.id === ev.track.id)) {
      remoteStream.addTrack(ev.track);
    }
    ui.hostVideo.srcObject = remoteStream;
    if (ev.track.kind === "video" && hostControls.send_host_video) {
      ui.hostVideoPlaceholder.hidden = true;
    }
    ui.hostVideo.play().then(() => {
      ui.unmuteHostBtn.hidden = !ui.hostVideo.muted;
    }).catch(() => {
      // Safari/iOS blocks unmuted autoplay: retry muted so host video plays immediately.
      ui.hostVideo.muted = true;
      ui.unmuteHostBtn.hidden = false;
      ui.hostVideo.play().catch(() => {});
    });
  };

  let offerSent = false;
  const pendingLocalIce = [];
  const sendLocalIce = (payload) => {
    fetch("/api/guest/ice", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify(payload),
    }).catch(() => {});
  };

  peer.onicecandidate = (ev) => {
    if (pc !== peer || !sessionActive) return;
    const payload = ev.candidate
      ? { candidate: ev.candidate.candidate, sdpMLineIndex: ev.candidate.sdpMLineIndex ?? 0 }
      : { candidate: null };
    if (!offerSent) {
      pendingLocalIce.push(payload);
    } else {
      sendLocalIce(payload);
    }
  };

  peer.oniceconnectionstatechange = () => {
    if (pc !== peer || !sessionActive) return;
    const st = peer.iceConnectionState;
    ui.connMeta.textContent = "ICE: " + st;
    if (st === "connected" || st === "completed") {
      iceRestartAttempts = 0;
      if (iceRestartTimer) {
        clearTimeout(iceRestartTimer);
        iceRestartTimer = null;
      }
      setStatus("Live", "live");
    } else if (st === "disconnected") {
      setStatus("Reconnecting…", "warn");
      scheduleIceRestart(2500);
    } else if (st === "failed") {
      setStatus("Connection lost — retrying…", "error");
      scheduleIceRestart(1000);
    }
  };

  peer.onconnectionstatechange = () => {
    if (pc !== peer || !sessionActive) return;
    if (peer.connectionState === "connected") {
      setStatus("Live", "live");
    } else if (peer.connectionState === "failed") {
      scheduleIceRestart(1500);
    }
  };

  try {
    const offer = await peer.createOffer({ iceRestart: Boolean(isRestart) });
    await peer.setLocalDescription(offer);
    const resp = await fetch("/api/guest/offer", {
      method: "POST",
      headers: authHeaders(),
      body: JSON.stringify({ sdp: offer.sdp, type: "offer", ice_restart: Boolean(isRestart) }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || "Signaling rejected offer (" + resp.status + ")");
    }
    if (pc !== peer || !sessionActive) return;
    offerSent = true;
    for (const loc of pendingLocalIce.splice(0, pendingLocalIce.length)) {
      sendLocalIce(loc);
    }
    await peer.setRemoteDescription({ type: "answer", sdp: data.sdp });
    remoteDescSet = true;
    const queued = pendingRemoteIce.splice(0, pendingRemoteIce.length);
    for (const c of queued) {
      await applyRemoteIce(c);
    }
  } catch (err) {
    if (pc !== peer || !sessionActive) return;
    setStatus("Connection error — retrying…", "error");
    ui.hostPlaceholderText.textContent = err.message || "Could not connect to host.";
    scheduleIceRestart(3000);
  }
}

function scheduleIceRestart(baseDelayMs) {
  if (!sessionActive || iceRestartTimer) return;
  iceRestartAttempts += 1;
  const delay = Math.min(15000, baseDelayMs * Math.min(4, iceRestartAttempts));
  iceRestartTimer = setTimeout(() => {
    iceRestartTimer = null;
    if (sessionActive) startWebRTC(true);
  }, delay);
}

async function leaveSession() {
  const cred = credential;
  sessionActive = false;
  callStarted = false;
  stopWaitingPreviewRefresh();
  stopEventStream();
  closePeer();
  stopLocalStream();
  if (cred) {
    credential = "";
    try {
      await fetch("/api/guest/leave", {
        method: "POST",
        headers: { Authorization: "Bearer " + cred, "Content-Type": "application/json" },
        body: "{}",
        keepalive: true,
      });
    } catch { /* ignore */ }
  }
  showError("You left the studio", "You have safely disconnected your camera and microphone.");
}

function endSessionLocally(title, message) {
  sessionActive = false;
  callStarted = false;
  credential = "";
  stopWaitingPreviewRefresh();
  stopEventStream();
  closePeer();
  stopLocalStream();
  showError(title, message);
}

// ------------------------------------------------------------------ init
ui.lobbyCamBtn.addEventListener("click", toggleCamera);
ui.stageCamBtn.addEventListener("click", toggleCamera);
ui.lobbyMicBtn.addEventListener("click", toggleMic);
ui.stageMicBtn.addEventListener("click", toggleMic);
ui.lobbyRetryMediaBtn.addEventListener("click", () => { openLocalMedia(); });
ui.camSelect.addEventListener("change", () => { openLocalMedia(); });
ui.micSelect.addEventListener("change", () => { openLocalMedia(); });
ui.qualitySelect.addEventListener("change", () => { openLocalMedia(); });
if (ui.stageDevicesBtn && ui.stageDevicesPanel) {
  ui.stageDevicesBtn.addEventListener("click", () => {
    ui.stageDevicesPanel.hidden = !ui.stageDevicesPanel.hidden;
    if (!ui.stageDevicesPanel.hidden) populateDeviceSelectors();
  });
}
if (ui.stageCamSelect) {
  ui.stageCamSelect.addEventListener("change", () => {
    ui.camSelect.value = ui.stageCamSelect.value;
    openLocalMedia();
  });
}
if (ui.stageMicSelect) {
  ui.stageMicSelect.addEventListener("change", () => {
    ui.micSelect.value = ui.stageMicSelect.value;
    openLocalMedia();
  });
}
if (ui.stageQualitySelect) {
  ui.stageQualitySelect.addEventListener("change", () => {
    ui.qualitySelect.value = ui.stageQualitySelect.value;
    openLocalMedia();
  });
}
if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
  navigator.mediaDevices.addEventListener("devicechange", () => { populateDeviceSelectors(); });
}
ui.joinBtn.addEventListener("click", () => { joinSession(); });
ui.guestName.addEventListener("keydown", (ev) => { if (ev.key === "Enter") joinSession(); });
ui.cancelWaitBtn.addEventListener("click", () => { leaveSession(); });
ui.leaveBtn.addEventListener("click", () => { leaveSession(); });
ui.reconnectBtn.addEventListener("click", () => { startWebRTC(true); });
ui.unmuteHostBtn.addEventListener("click", () => {
  ui.hostVideo.muted = false;
  ui.hostVideo.play().catch(() => {});
  ui.unmuteHostBtn.hidden = true;
});

window.addEventListener("pagehide", () => {
  if (sessionActive && credential) {
    fetch("/api/guest/leave", {
      method: "POST",
      headers: { Authorization: "Bearer " + credential, "Content-Type": "application/json" },
      body: "{}",
      keepalive: true,
    }).catch(() => {});
  }
});

async function boot() {
  inviteToken = readInviteToken();
  if (!inviteToken) {
    showError(
      "Missing invitation link",
      "Open the full Remote Guest invitation link shared by your AnyCam host."
    );
    return;
  }
  try {
    const saved = localStorage.getItem("anycam-guest-name");
    if (saved) ui.guestName.value = saved;
  } catch { /* ignore */ }
  showView("lobby");
  setStatus("Preview", "");
  await openLocalMedia();
}

window.addEventListener("hashchange", () => {
  if (!sessionActive && window.location.hash.includes("invite=")) {
    boot();
  }
});

boot();
