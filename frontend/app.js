/* CampusStrangers SPA Client */
(() => {
  "use strict";

  const TOKEN_KEY = "cs_session_token";
  const ADMIN_KEY = "cs_admin_token";
  const THEME_KEY = "cs_theme";
  const REACTIONS = ["❤️", "😂", "👍", "😮", "😢", "🔥"];

  const state = {
    meta: null,
    token: localStorage.getItem(TOKEN_KEY) || "",
    adminToken: sessionStorage.getItem(ADMIN_KEY) || "",
    user: null,
    ws: null,
    wsConnected: false,
    scope: "any_campus",
    selectedInterests: new Set(),
    searchTimerId: null,
    searchSeconds: 0,
    pendingPollId: null,
    roomId: null,
    partner: null,
    chatActive: false,
    messages: [], // local in-memory chat log for "Save chat"
    replyTo: null, // { id, text }
    typingTimeout: null,
    isTypingSent: false,
    friendState: "none", // none | sent | received | accepted
    friends: [],
    activeView: "landing",
    adminTab: "ids",
  };

  const $ = (id) => document.getElementById(id);

  const views = {
    landing: $("viewLanding"),
    verify: $("viewVerify"),
    lobby: $("viewLobby"),
    searching: $("viewSearching"),
    chat: $("viewChat"),
    admin: $("viewAdmin"),
  };

  function showView(name) {
    state.activeView = name;
    Object.entries(views).forEach(([k, el]) => {
      el.classList.toggle("hidden", k !== name);
    });
    if (name !== "verify") stopPendingPoll();
    if (name !== "searching") stopSearchTimer();
  }

  function toast(msg, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("toastStack").appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 220);
    }, 3600);
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (state.token && !headers["X-Session-Token"]) {
      headers["X-Session-Token"] = state.token;
    }
    if (opts.body && !(opts.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = {};
    }
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  function updateLiveStats(live) {
    if (!live) return;
    const online = live.online_users ?? 0;
    const waiting = live.waiting_users ?? 0;
    $("liveCount").textContent = `${online} online`;
    $("lobbyOnlineText").textContent = `${online} verified student${online === 1 ? "" : "s"} online`;
    $("lobbyWaitingText").textContent = `${waiting} waiting`;
  }

  function escapeText(str) {
    const d = document.createElement("div");
    d.textContent = str ?? "";
    return d.innerHTML;
  }

  function formatTime(ts) {
    const d = new Date(ts * 1000);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  // ------------------------------------------------------------------
  // Bootstrap & Theme
  // ------------------------------------------------------------------
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem(THEME_KEY, theme);
  }

  async function bootstrap() {
    applyTheme(localStorage.getItem(THEME_KEY) || "dark");
    try {
      state.meta = await api("/api/meta");
      populateSelects();
      updateLiveStats(state.meta.live);
    } catch (e) {
      toast("Could not reach server metadata.", "err");
    }

    if (state.token) {
      try {
        const res = await api("/api/me");
        state.user = res.user;
        updateLiveStats(res.live);
        syncHeaderForUser();
        if (state.user.verified) {
          loadFriends();
        }
      } catch {
        // Stale token; clear it cleanly
        state.token = "";
        localStorage.removeItem(TOKEN_KEY);
      }
    }

    // Periodically refresh online count while idle
    setInterval(async () => {
      if (state.wsConnected) return;
      try {
        const meta = await api("/api/meta");
        updateLiveStats(meta.live);
      } catch {}
    }, 15000);
  }

  function populateSelects() {
    const { campuses = [], departments = [], interests = [] } = state.meta || {};
    const campusOptions = campuses
      .map((c) => `<option value="${escapeText(c.code)}">${escapeText(c.name)} (${escapeText(c.code)})</option>`)
      .join("");
    $("emailCampusSelect").innerHTML = campusOptions;
    $("idCampusSelect").innerHTML = campusOptions;

    const deptOptions = departments
      .map((d) => `<option value="${escapeText(d)}">${escapeText(d)}</option>`)
      .join("");
    $("emailDeptSelect").innerHTML = deptOptions;
    $("idDeptSelect").innerHTML = deptOptions;

    updateEmailDomainHint();

    const chipsWrap = $("interestChips");
    chipsWrap.innerHTML = "";
    interests.forEach((interest) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip";
      btn.textContent = interest;
      btn.addEventListener("click", () => {
        if (state.selectedInterests.has(interest)) {
          state.selectedInterests.delete(interest);
          btn.classList.remove("active");
        } else {
          state.selectedInterests.add(interest);
          btn.classList.add("active");
        }
      });
      chipsWrap.appendChild(btn);
    });
  }

  function updateEmailDomainHint() {
    const code = $("emailCampusSelect").value;
    const campus = (state.meta?.campuses || []).find((c) => c.code === code);
    if (campus && campus.domains && campus.domains.length) {
      $("emailDomainHint").innerHTML = `Expected domain: ${campus.domains.map((d) => `<code>@${escapeText(d)}</code>`).join(" or ")}. No email? Use <strong>ID Card Photo</strong>.`;
    } else {
      $("emailDomainHint").innerHTML = `Accepts official university domains (<code>.edu.bd</code>, <code>.ac.bd</code>, <code>.edu</code>).`;
    }
  }

  function syncHeaderForUser() {
    if (!state.user) {
      $("friendsToggleBtn").classList.add("hidden");
      return;
    }
    $("myAliasLabel").textContent = state.user.displayAlias || "Student";
    if (state.user.verified) {
      $("friendsToggleBtn").classList.remove("hidden");
      const badgeLabel = state.user.campusCode
        ? `Verified · ${state.user.campusCode}`
        : "Verified Student";
      $("myVerifiedBadge").querySelector("span").textContent = badgeLabel;
    } else {
      $("friendsToggleBtn").classList.add("hidden");
    }
  }

  async function ensureSession() {
    if (state.user && state.token) return state.user;
    const res = await api("/api/session", { method: "POST" });
    state.token = res.token;
    state.user = res.user;
    localStorage.setItem(TOKEN_KEY, state.token);
    syncHeaderForUser();
    return state.user;
  }

  function routeAfterRules() {
    if (!state.user) return;
    if (state.user.isBanned) {
      toast(state.user.banReason || "Your account is banned.", "err");
      return;
    }
    if (state.user.verified) {
      syncHeaderForUser();
      loadFriends();
      connectWS();
      showView("lobby");
      return;
    }
    showView("verify");
    renderVerifyState();
  }

  // ------------------------------------------------------------------
  // Dual Verification (Campus Email OTP + ID Card Photo)
  // ------------------------------------------------------------------
  function renderVerifyState() {
    const u = state.user;
    $("verifyError").classList.add("hidden");
    if (u?.verificationStatus === "rejected" && u.rejectionReason) {
      $("verifyRejection").textContent = `Previous ID submission rejected: ${u.rejectionReason}`;
      $("verifyRejection").classList.remove("hidden");
    } else {
      $("verifyRejection").classList.add("hidden");
    }

    if (u?.verificationStatus === "pending") {
      $("verifyFormWrap").classList.add("hidden");
      $("pendingReviewBox").classList.remove("hidden");
      const info = u.latestIdVerification;
      if (info) {
        $("pendingSummary").textContent = `Checking ${info.campus_code} (${info.department}) · ID ${info.student_id_masked}. Updates automatically every few seconds.`;
      }
      startPendingPoll();
    } else {
      stopPendingPoll();
      $("pendingReviewBox").classList.add("hidden");
      $("verifyFormWrap").classList.remove("hidden");
    }
  }

  function showVerifyError(msg) {
    const box = $("verifyError");
    box.textContent = msg;
    box.classList.remove("hidden");
  }

  function switchVerifyTab(tab) {
    const isEmail = tab === "email";
    $("tabEmailBtn").classList.toggle("active", isEmail);
    $("tabIdBtn").classList.toggle("active", !isEmail);
    $("tabEmailPanel").classList.toggle("hidden", !isEmail);
    $("tabIdPanel").classList.toggle("hidden", isEmail);
    $("verifyError").classList.add("hidden");
  }

  async function handleSendOtp() {
    $("verifyError").classList.add("hidden");
    const email = $("campusEmailInput").value.trim();
    const campusCode = $("emailCampusSelect").value;
    const department = $("emailDeptSelect").value;
    if (!email) {
      showVerifyError("Please enter your campus email address.");
      return;
    }
    const btn = $("sendOtpBtn");
    btn.disabled = true;
    btn.textContent = "Sending…";
    try {
      const res = await api("/api/verify/email/request", {
        method: "POST",
        body: JSON.stringify({ email, campusCode, department }),
      });
      $("otpStepBox").classList.remove("hidden");
      $("otpSentHint").textContent = `Code sent to ${res.emailMasked} (${res.campusName}). Expires in 5 minutes.`;
      if (res.devOtpPreview) {
        const banner = $("devOtpBanner");
        banner.innerHTML = `<strong>DEV mode (no SMTP configured):</strong> Your OTP code is <code>${escapeText(res.devOtpPreview)}</code>`;
        banner.classList.remove("hidden");
      } else {
        $("devOtpBanner").classList.add("hidden");
      }
      $("otpCodeInput").focus();
      toast("OTP generated! Check below.", "ok");
    } catch (err) {
      showVerifyError(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Resend OTP code";
    }
  }

  async function handleConfirmOtp() {
    $("verifyError").classList.add("hidden");
    const code = $("otpCodeInput").value.trim();
    if (!/^\d{6}$/.test(code)) {
      showVerifyError("Enter the 6-digit numeric OTP code.");
      return;
    }
    const btn = $("confirmOtpBtn");
    btn.disabled = true;
    try {
      const res = await api("/api/verify/email/confirm", {
        method: "POST",
        body: JSON.stringify({ code, department: $("emailDeptSelect").value }),
      });
      state.user = res.user;
      toast(`Verified as ${state.user.campusCode} student!`, "ok");
      syncHeaderForUser();
      loadFriends();
      connectWS();
      showView("lobby");
    } catch (err) {
      showVerifyError(err.message);
    } finally {
      btn.disabled = false;
    }
  }

  function handleIdFilePreview(file) {
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) {
      showVerifyError("ID card photo must be 5 MB or smaller.");
      return;
    }
    const url = URL.createObjectURL(file);
    $("idPreviewImg").src = url;
    $("idPreviewImg").classList.remove("hidden");
    $("dropzonePlaceholder").classList.add("hidden");
  }

  async function handleSubmitIdCard() {
    $("verifyError").classList.add("hidden");
    const file = $("idPhotoInput").files[0];
    const studentId = $("studentIdInput").value.trim();
    if (!studentId) {
      showVerifyError("Please enter your student ID number.");
      return;
    }
    if (!file) {
      showVerifyError("Please upload a clear photo of your student ID card.");
      return;
    }
    const fd = new FormData();
    fd.append("campusCode", $("idCampusSelect").value);
    fd.append("department", $("idDeptSelect").value);
    fd.append("studentId", studentId);
    fd.append("fullNameHint", $("fullNameHintInput").value.trim());
    fd.append("idPhoto", file);

    const btn = $("submitIdBtn");
    btn.disabled = true;
    btn.textContent = "Uploading securely…";
    try {
      const res = await api("/api/verify/id-card", { method: "POST", body: fd });
      state.user = res.user;
      toast("ID card submitted for moderator review!", "ok");
      renderVerifyState();
    } catch (err) {
      showVerifyError(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Submit ID for verification";
    }
  }

  function startPendingPoll() {
    stopPendingPoll();
    state.pendingPollId = setInterval(refreshVerificationStatus, 4000);
  }
  function stopPendingPoll() {
    if (state.pendingPollId) {
      clearInterval(state.pendingPollId);
      state.pendingPollId = null;
    }
  }

  async function refreshVerificationStatus() {
    if (!state.token) return;
    try {
      const res = await api("/api/me");
      state.user = res.user;
      updateLiveStats(res.live);
      if (state.user.verified) {
        stopPendingPoll();
        toast(`Approved! Verified as ${state.user.campusCode} student.`, "ok");
        syncHeaderForUser();
        loadFriends();
        connectWS();
        showView("lobby");
      } else if (state.user.verificationStatus === "rejected") {
        stopPendingPoll();
        renderVerifyState();
      }
    } catch {}
  }

  // ------------------------------------------------------------------
  // WebSocket Matching & Real-Time Chat
  // ------------------------------------------------------------------
  function connectWS() {
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws?token=${encodeURIComponent(state.token)}`);
    state.ws = ws;

    ws.onopen = () => {
      state.wsConnected = true;
    };

    ws.onmessage = (ev) => {
      let data;
      try {
        data = JSON.parse(ev.data);
      } catch {
        return;
      }
      handleWsEvent(data);
    };

    ws.onclose = () => {
      state.wsConnected = false;
      if (state.activeView === "chat" && state.chatActive) {
        addSystemMessage("Connection interrupted — reconnecting…", "warn");
      }
      // Auto-reconnect gently if still verified
      if (state.user?.verified && !state.user?.isBanned) {
        setTimeout(() => {
          if (state.ws === ws) {
            state.ws = null;
            connectWS();
          }
        }, 2500);
      }
    };
  }

  function wsSend(payload) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify(payload));
      return true;
    }
    connectWS();
    toast("Connecting to chat server — try again in a second.", "warn");
    return false;
  }

  function currentPreferences() {
    return {
      scope: state.scope,
      preferSameDept: $("preferSameDeptToggle").checked,
      hideCampus: $("hideCampusToggle").checked,
      interests: Array.from(state.selectedInterests),
    };
  }

  function startSearch() {
    if (!wsSend({ action: "join", preferences: currentPreferences() })) return;
    enterSearchingView();
  }

  function enterSearchingView() {
    const scopeLabels = {
      any_campus: "Any verified campus",
      my_campus: `Only ${state.user?.campusCode || "my campus"}`,
      cross_campus: "Other campuses only",
    };
    $("searchScopeLabel").textContent = scopeLabels[state.scope] || "Any verified campus";
    $("searchStatusText").textContent = "Matching based on your preferences…";
    state.searchSeconds = 0;
    $("searchTimer").textContent = "0s";
    showView("searching");
    stopSearchTimer();
    state.searchTimerId = setInterval(() => {
      state.searchSeconds += 1;
      $("searchTimer").textContent = `${state.searchSeconds}s`;
      if (state.searchSeconds === 6) {
        $("searchStatusText").textContent = "Relaxing interest/department preference inside your campus rule…";
      } else if (state.searchSeconds === 15) {
        $("searchStatusText").textContent = "Still looking — open a second browser tab (Incognito) to test live matching!";
      }
    }, 1000);
  }

  function stopSearchTimer() {
    if (state.searchTimerId) {
      clearInterval(state.searchTimerId);
      state.searchTimerId = null;
    }
  }

  function handleWsEvent(ev) {
    switch (ev.event) {
      case "connected":
      case "pong":
        $("liveCount").textContent = `${ev.online} online`;
        $("lobbyOnlineText").textContent = `${ev.online} verified student${ev.online === 1 ? "" : "s"} online`;
        break;

      case "searching":
        $("lobbyWaitingText").textContent = `${ev.waiting} waiting`;
        break;

      case "search_cancelled":
        showView("lobby");
        break;

      case "matched":
        enterChatRoom(ev);
        break;

      case "message":
        appendChatMessage({
          id: ev.id,
          sender: "them",
          text: ev.text,
          ts: ev.ts,
          replyPreview: ev.replyPreview,
        });
        break;

      case "message_ack":
        appendChatMessage({
          id: ev.id,
          sender: "me",
          text: ev.text,
          ts: ev.ts,
          replyPreview: ev.replyPreview,
        });
        if (ev.warnings && ev.warnings.length) {
          ev.warnings.forEach((w) => addSystemMessage(w, "warn"));
        }
        break;

      case "message_blocked":
        addSystemMessage(ev.message, "danger");
        break;

      case "typing":
        $("typingIndicator").classList.toggle("hidden", !ev.isTyping || !state.chatActive);
        break;

      case "reaction":
        updateMessageReactions(ev.messageId, ev.reactions || []);
        break;

      case "friend_request_sent":
        state.friendState = "sent";
        updateFriendButton();
        addSystemMessage("Friend request sent. Waiting for stranger to agree…", "ok");
        break;

      case "friend_request_received":
        state.friendState = "received";
        updateFriendButton();
        addSystemMessage("Stranger wants to add you as a friend! Click Accept friend to reveal aliases.", "ok");
        break;

      case "friend_accepted":
        state.friendState = "accepted";
        updateFriendButton();
        const f = ev.friend;
        addSystemMessage(
          `You're now friends with ${f.display_alias} (${f.campus_code || "Verified"} · ${f.department || "Student"})! Saved in your Friends drawer.`,
          "ok"
        );
        loadFriends();
        break;

      case "partner_reconnecting":
        addSystemMessage(`Stranger lost connection — waiting ${ev.graceSeconds}s for reconnect…`, "warn");
        break;

      case "partner_reconnected":
        addSystemMessage("Stranger reconnected.", "ok");
        break;

      case "partner_left":
        endChatUI(ev.message || "Stranger left the chat. Chat cleared from server.");
        break;

      case "blocked_ok":
        endChatUI(ev.message || "Stranger blocked.");
        break;

      case "report_submitted":
        endChatUI(ev.message || "Report submitted for review.");
        toast("Report submitted to moderators.", "ok");
        break;

      case "banned":
        state.user.isBanned = true;
        toast(ev.message || "Your account has been banned.", "err");
        showView("landing");
        break;

      case "error":
        toast(ev.message || "Action error", "warn");
        break;
    }
  }

  function enterChatRoom(ev) {
    stopSearchTimer();
    state.roomId = ev.roomId;
    state.partner = ev.partner;
    state.chatActive = true;
    state.messages = [];
    state.replyTo = null;
    state.friendState = "none";

    $("partnerBadge").textContent = ev.partner.badge || "Verified Student";
    $("sameCampusChip").classList.toggle("hidden", !ev.partner.sameCampus);
    $("chatSubtext").textContent = "Anonymous · ephemeral room · not stored on server";
    $("messagesList").innerHTML = "";
    $("replyBanner").classList.add("hidden");
    $("typingIndicator").classList.add("hidden");
    $("chatEndedBar").classList.add("hidden");
    $("chatForm").classList.remove("hidden");
    $("chatInput").disabled = false;
    $("sendBtn").disabled = false;
    updateFriendButton();

    const shared = ev.partner.sharedInterests || [];
    if (shared.length) {
      $("sharedBar").innerHTML = `<strong>Shared interests:</strong> ${shared.map((i) => `<span class="chip-mini">${escapeText(i)}</span>`).join(" ")}`;
      $("sharedBar").classList.remove("hidden");
    } else {
      $("sharedBar").classList.add("hidden");
    }

    addSystemMessage(`Connected with ${ev.partner.badge}. Say hi! Keep personal info private.`, "ok");
    if (ev.relaxedMatch) {
      addSystemMessage("Soft filters relaxed after waiting — campus scope rule was strictly preserved.", "info");
    }
    showView("chat");
    $("chatInput").focus();
  }

  function endChatUI(message) {
    state.chatActive = false;
    $("typingIndicator").classList.add("hidden");
    $("replyBanner").classList.add("hidden");
    $("chatEndedText").textContent = message;
    $("chatEndedBar").classList.remove("hidden");
    $("chatForm").classList.add("hidden");
    $("friendBtn").disabled = true;
    addSystemMessage(message, "warn");
  }

  function updateFriendButton() {
    const btn = $("friendBtn");
    const lbl = $("friendBtnLabel");
    btn.classList.remove("pending");
    btn.disabled = !state.chatActive;
    if (state.friendState === "sent") {
      lbl.textContent = "Requested…";
      btn.classList.add("pending");
      btn.disabled = true;
    } else if (state.friendState === "received") {
      lbl.textContent = "Accept friend";
      btn.classList.add("pending");
    } else if (state.friendState === "accepted") {
      lbl.textContent = "Friends ✓";
      btn.disabled = true;
    } else {
      lbl.textContent = "Add friend";
    }
  }

  function addSystemMessage(text, kind = "info") {
    const div = document.createElement("div");
    div.className = `sys-msg ${kind}`;
    div.textContent = text;
    $("messagesList").appendChild(div);
    scrollToBottom();
  }

  function appendChatMessage({ id, sender, text, ts, replyPreview }) {
    state.messages.push({ id, sender, text, ts });
    const row = document.createElement("div");
    row.className = `msg-row ${sender}`;
    row.dataset.msgId = id;

    const wrap = document.createElement("div");
    wrap.className = "bubble-wrap";

    const bubble = document.createElement("div");
    bubble.className = "bubble";
    if (replyPreview) {
      const q = document.createElement("div");
      q.className = "reply-quote";
      q.textContent = replyPreview;
      bubble.appendChild(q);
    }
    const body = document.createElement("div");
    body.textContent = text;
    bubble.appendChild(body);

    const tools = document.createElement("div");
    tools.className = "msg-tools";
    const reactBtn = document.createElement("button");
    reactBtn.type = "button";
    reactBtn.className = "mini-tool";
    reactBtn.textContent = "😊";
    reactBtn.title = "React";
    reactBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleReactionPicker(row, id);
    });

    const replyBtn = document.createElement("button");
    replyBtn.type = "button";
    replyBtn.className = "mini-tool";
    replyBtn.textContent = "↩";
    replyBtn.title = "Reply";
    replyBtn.addEventListener("click", () => {
      state.replyTo = { id, text: text.slice(0, 70) };
      $("replyBannerText").textContent = `Replying to: "${state.replyTo.text}"`;
      $("replyBanner").classList.remove("hidden");
      $("chatInput").focus();
    });

    tools.appendChild(reactBtn);
    tools.appendChild(replyBtn);
    wrap.appendChild(bubble);
    wrap.appendChild(tools);

    const reactBar = document.createElement("div");
    reactBar.className = "reaction-bar hidden";

    const meta = document.createElement("div");
    meta.className = "msg-meta";
    meta.textContent = `${formatTime(ts)}${sender === "me" ? " · ✓" : ""}`;

    row.appendChild(wrap);
    row.appendChild(reactBar);
    row.appendChild(meta);
    $("messagesList").appendChild(row);
    scrollToBottom();
  }

  function toggleReactionPicker(row, msgId) {
    document.querySelectorAll(".reaction-picker").forEach((el) => el.remove());
    const picker = document.createElement("div");
    picker.className = "reaction-picker";
    REACTIONS.forEach((emoji) => {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = emoji;
      b.addEventListener("click", (e) => {
        e.stopPropagation();
        wsSend({ action: "reaction", messageId: msgId, emoji });
        picker.remove();
      });
      picker.appendChild(b);
    });
    row.appendChild(picker);
  }

  function updateMessageReactions(msgId, reactions) {
    const row = document.querySelector(`.msg-row[data-msg-id="${msgId}"]`);
    if (!row) return;
    const bar = row.querySelector(".reaction-bar");
    bar.innerHTML = "";
    if (!reactions.length) {
      bar.classList.add("hidden");
      return;
    }
    const counts = {};
    reactions.forEach((e) => { counts[e] = (counts[e] || 0) + 1; });
    Object.entries(counts).forEach(([emoji, c]) => {
      const pill = document.createElement("span");
      pill.className = "reaction-pill";
      pill.textContent = c > 1 ? `${emoji} ${c}` : emoji;
      bar.appendChild(pill);
    });
    bar.classList.remove("hidden");
  }

  function scrollToBottom() {
    const list = $("messagesList");
    list.scrollTop = list.scrollHeight;
  }

  function saveChatLocally() {
    if (!state.messages.length) {
      toast("No messages to save yet.", "warn");
      return;
    }
    const partner = state.partner?.badge || "Verified Student";
    const lines = [
      `CampusStrangers — Local Chat Export`,
      `Partner: ${partner}`,
      `Exported: ${new Date().toLocaleString()}`,
      `Note: Saved only on your device.`,
      "----------------------------------------",
      ...state.messages.map((m) => `[${formatTime(m.ts)}] ${m.sender === "me" ? "You" : partner}: ${m.text}`),
    ];
    const blob = new Blob([lines.join("\n")], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `campus-chat-${Date.now()}.txt`;
    a.click();
    URL.revokeObjectURL(a.href);
    toast("Chat saved to your device.", "ok");
  }

  // ------------------------------------------------------------------
  // Friends Drawer
  // ------------------------------------------------------------------
  async function loadFriends() {
    if (!state.token || !state.user?.verified) return;
    try {
      const res = await api("/api/friends");
      state.friends = res.friends || [];
      const badge = $("friendsBadge");
      badge.textContent = String(state.friends.length);
      badge.classList.toggle("hidden", state.friends.length === 0);
      renderFriends();
    } catch {}
  }

  function renderFriends() {
    const list = $("friendsList");
    if (!state.friends.length) {
      list.innerHTML = `<p class="muted sm">No friends yet. When you vibe with a stranger, both click <strong>Add friend</strong> to save them here.</p>`;
      return;
    }
    list.innerHTML = state.friends
      .map(
        (f) => `
        <div class="friend-item">
          <strong>${escapeText(f.display_alias)}</strong>
          <span>${escapeText(f.campus_code || "Verified")} · ${escapeText(f.department || "Student")}</span>
        </div>`
      )
      .join("");
  }

  // ------------------------------------------------------------------
  // Admin Console
  // ------------------------------------------------------------------
  function openAdminView() {
    showView("admin");
    if (state.adminToken) {
      loadAdminOverview();
    } else {
      $("adminLoginBox").classList.remove("hidden");
      $("adminDashboard").classList.add("hidden");
    }
  }

  async function adminApi(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {}, { "X-Admin-Token": state.adminToken });
    return api(path, Object.assign({}, opts, { headers }));
  }

  async function handleAdminLogin() {
    const pass = $("adminPassInput").value.trim();
    if (!pass) return;
    state.adminToken = pass;
    try {
      await loadAdminOverview();
      sessionStorage.setItem(ADMIN_KEY, pass);
      toast("Moderator console unlocked.", "ok");
    } catch (err) {
      state.adminToken = "";
      sessionStorage.removeItem(ADMIN_KEY);
      toast(err.message, "err");
    }
  }

  async function loadAdminOverview() {
    const data = await adminApi("/api/admin/overview");
    $("adminLoginBox").classList.add("hidden");
    $("adminDashboard").classList.remove("hidden");

    const s = data.stats;
    const l = data.live;
    $("adminStatsGrid").innerHTML = `
      <div class="stat-card"><div class="val">${l.online_users}</div><div class="lbl">Online now</div></div>
      <div class="stat-card"><div class="val">${l.active_rooms}</div><div class="lbl">Active rooms</div></div>
      <div class="stat-card"><div class="val">${s.verified_users}</div><div class="lbl">Verified students</div></div>
      <div class="stat-card"><div class="val">${s.pending_ids}</div><div class="lbl">Pending IDs</div></div>
      <div class="stat-card"><div class="val">${s.open_reports}</div><div class="lbl">Open reports</div></div>
      <div class="stat-card"><div class="val">${s.banned_users}</div><div class="lbl">Banned</div></div>
    `;
    $("pendingIdsCount").textContent = String(data.pendingVerifications.length);
    $("openReportsCount").textContent = String(data.openReports.length);

    renderAdminIds(data.pendingVerifications);
    renderAdminReports(data.openReports);
  }

  function renderAdminIds(items) {
    const wrap = $("adminIdsList");
    if (!items.length) {
      wrap.innerHTML = `<div class="muted sm">No pending student ID card submissions right now.</div>`;
      return;
    }
    wrap.innerHTML = "";
    items.forEach((v) => {
      const card = document.createElement("div");
      card.className = "admin-card";
      const dupWarn =
        v.duplicate_id_count > 0 || v.duplicate_image_count > 0
          ? `<div class="alert warn" style="margin:6px 0">Duplicate signal: ID matches ${v.duplicate_id_count}, photo matches ${v.duplicate_image_count} previous submission(s).</div>`
          : "";
      const imgUrl = `/api/admin/verifications/${encodeURIComponent(v.id)}/image?token=${encodeURIComponent(state.adminToken)}`;
      card.innerHTML = `
        <a href="${imgUrl}" target="_blank" rel="noopener">
          <img class="admin-id-img" src="${imgUrl}" alt="Student ID card for ${escapeText(v.campus_code)}" />
        </a>
        <div>
          <h4>${escapeText(v.campus_code)} · ${escapeText(v.department)}</h4>
          <div class="admin-meta">
            <span>ID: <code>${escapeText(v.student_id_masked)}</code></span>
            ${v.full_name_hint ? `<span>Name hint: ${escapeText(v.full_name_hint)}</span>` : ""}
            <span>Submitted: ${formatTime(v.created_at)}</span>
          </div>
          ${dupWarn}
          <div class="admin-actions">
            <input type="text" class="admin-note-input" placeholder="Note / rejection reason (optional)" />
            <button type="button" class="primary-btn sm" data-action="approved">Approve & purge photo</button>
            <button type="button" class="danger-btn sm" data-action="rejected">Reject & purge photo</button>
          </div>
        </div>
      `;
      card.querySelectorAll("button[data-action]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const decision = btn.dataset.action;
          const note = card.querySelector(".admin-note-input").value.trim();
          btn.disabled = true;
          try {
            const res = await adminApi(`/api/admin/verifications/${encodeURIComponent(v.id)}/review`, {
              method: "POST",
              body: JSON.stringify({ decision, adminNote: note }),
            });
            toast(`Marked ${decision}. ID photo purged: ${res.imagePurged ? "yes" : "already gone"}.`, "ok");
            loadAdminOverview();
          } catch (err) {
            toast(err.message, "err");
            btn.disabled = false;
          }
        });
      });
      wrap.appendChild(card);
    });
  }

  function renderAdminReports(items) {
    const wrap = $("adminReportsList");
    if (!items.length) {
      wrap.innerHTML = `<div class="muted sm">No open abuse reports.</div>`;
      return;
    }
    wrap.innerHTML = "";
    items.forEach((r) => {
      const card = document.createElement("div");
      card.className = "admin-card report-card";
      const transcriptHtml = (r.transcript || []).length
        ? r.transcript
            .map(
              (m) =>
                `<div class="transcript-line"><strong>${m.sender_id === r.reported_id ? "Reported" : "Reporter"} (${escapeText(m.sender_label)}):</strong> ${escapeText(m.text)}</div>`
            )
            .join("")
        : `<span class="muted">No messages were sent before the report.</span>`;
      card.innerHTML = `
        <div>
          <h4>${escapeText(r.reason)}</h4>
          <div class="admin-meta">
            <span>Reporter campus: ${escapeText(r.reporter_campus || "N/A")}</span>
            <span>Reported campus: ${escapeText(r.reported_campus || "N/A")}</span>
            <span>Room: <code>${escapeText(r.room_id)}</code></span>
            <span>${formatTime(r.created_at)}</span>
          </div>
          ${r.details ? `<p class="sm muted" style="margin:0 0 6px">"${escapeText(r.details)}"</p>` : ""}
          <div class="transcript-box">${transcriptHtml}</div>
          <div class="admin-actions">
            <input type="text" class="admin-note-input" placeholder="Moderator note (optional)" />
            <button type="button" class="ghost-btn sm" data-resolve="dismissed">Dismiss</button>
            <button type="button" class="primary-btn sm" data-resolve="actioned">Mark reviewed</button>
            <button type="button" class="danger-btn sm" data-resolve="ban">Ban reported student</button>
          </div>
        </div>
      `;
      card.querySelectorAll("button[data-resolve]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const mode = btn.dataset.resolve;
          const note = card.querySelector(".admin-note-input").value.trim();
          btn.disabled = true;
          try {
            await adminApi(`/api/admin/reports/${encodeURIComponent(r.id)}/resolve`, {
              method: "POST",
              body: JSON.stringify({
                status: mode === "dismissed" ? "dismissed" : "actioned",
                adminNote: note,
                banReported: mode === "ban",
              }),
            });
            toast(mode === "ban" ? "Student banned by ID/email/account." : "Report updated.", "ok");
            loadAdminOverview();
          } catch (err) {
            toast(err.message, "err");
            btn.disabled = false;
          }
        });
      });
      wrap.appendChild(card);
    });
  }

  // ------------------------------------------------------------------
  // Event Wiring
  // ------------------------------------------------------------------
  document.addEventListener("click", () => {
    document.querySelectorAll(".reaction-picker").forEach((el) => el.remove());
  });

  $("themeToggleBtn").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    applyTheme(next);
  });

  $("brandBtn").addEventListener("click", () => {
    if (state.chatActive) {
      wsSend({ action: "leave" });
      state.chatActive = false;
    }
    if (state.user?.verified) showView("lobby");
    else showView("landing");
  });

  $("startChattingBtn").addEventListener("click", async () => {
    try {
      await ensureSession();
      if (!state.user.rulesAccepted) {
        $("rulesModal").classList.remove("hidden");
      } else {
        routeAfterRules();
      }
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("rulesCancelBtn").addEventListener("click", () => $("rulesModal").classList.add("hidden"));
  $("rulesAgreeBtn").addEventListener("click", async () => {
    try {
      const res = await api("/api/me/accept-rules", { method: "POST" });
      state.user = res.user;
      $("rulesModal").classList.add("hidden");
      routeAfterRules();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Verification events
  $("tabEmailBtn").addEventListener("click", () => switchVerifyTab("email"));
  $("tabIdBtn").addEventListener("click", () => switchVerifyTab("id"));
  $("emailCampusSelect").addEventListener("change", updateEmailDomainHint);
  $("sendOtpBtn").addEventListener("click", handleSendOtp);
  $("confirmOtpBtn").addEventListener("click", handleConfirmOtp);
  $("otpCodeInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") handleConfirmOtp();
  });

  $("idPhotoInput").addEventListener("change", (e) => handleIdFilePreview(e.target.files[0]));
  const dz = $("idDropzone");
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("drag");
    const file = e.dataTransfer.files[0];
    if (file) {
      $("idPhotoInput").files = e.dataTransfer.files;
      handleIdFilePreview(file);
    }
  });
  $("submitIdBtn").addEventListener("click", handleSubmitIdCard);
  $("refreshStatusBtn").addEventListener("click", refreshVerificationStatus);
  $("switchToEmailBtn").addEventListener("click", () => {
    stopPendingPoll();
    $("pendingReviewBox").classList.add("hidden");
    $("verifyFormWrap").classList.remove("hidden");
    switchVerifyTab("email");
  });

  // Lobby events
  document.querySelectorAll(".scope-card").forEach((card) => {
    card.addEventListener("click", () => {
      document.querySelectorAll(".scope-card").forEach((c) => c.classList.remove("active"));
      card.classList.add("active");
      state.scope = card.dataset.scope;
    });
  });
  $("findMatchBtn").addEventListener("click", startSearch);
  $("cancelSearchBtn").addEventListener("click", () => {
    wsSend({ action: "cancel_search" });
    showView("lobby");
  });

  // Alias Modal
  $("editAliasBtn").addEventListener("click", () => {
    $("aliasInput").value = state.user?.displayAlias || "";
    $("aliasModal").classList.remove("hidden");
    $("aliasInput").focus();
  });
  $("aliasCancelBtn").addEventListener("click", () => $("aliasModal").classList.add("hidden"));
  $("aliasSaveBtn").addEventListener("click", async () => {
    const alias = $("aliasInput").value.trim();
    try {
      const res = await api("/api/me/profile", {
        method: "POST",
        body: JSON.stringify({ displayAlias: alias }),
      });
      state.user = res.user;
      syncHeaderForUser();
      $("aliasModal").classList.add("hidden");
      toast("Display alias updated.", "ok");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Chat events
  $("chatForm").addEventListener("submit", (e) => {
    e.preventDefault();
    if (!state.chatActive) return;
    const text = $("chatInput").value.trim();
    if (!text) return;
    const payload = {
      action: "message",
      text,
      clientId: String(Date.now()),
    };
    if (state.replyTo) {
      payload.replyToId = state.replyTo.id;
    }
    if (wsSend(payload)) {
      $("chatInput").value = "";
      state.replyTo = null;
      $("replyBanner").classList.add("hidden");
      if (state.isTypingSent) {
        wsSend({ action: "typing", isTyping: false });
        state.isTypingSent = false;
      }
    }
  });

  $("chatInput").addEventListener("input", () => {
    if (!state.chatActive) return;
    if (!state.isTypingSent) {
      wsSend({ action: "typing", isTyping: true });
      state.isTypingSent = true;
    }
    clearTimeout(state.typingTimeout);
    state.typingTimeout = setTimeout(() => {
      if (state.isTypingSent && state.chatActive) {
        wsSend({ action: "typing", isTyping: false });
        state.isTypingSent = false;
      }
    }, 1400);
  });

  $("chatInput").addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.replyTo) {
      state.replyTo = null;
      $("replyBanner").classList.add("hidden");
    }
  });

  $("cancelReplyBtn").addEventListener("click", () => {
    state.replyTo = null;
    $("replyBanner").classList.add("hidden");
  });

  $("nextBtn").addEventListener("click", () => {
    wsSend({ action: "next", preferences: currentPreferences() });
    enterSearchingView();
  });
  $("endedNextBtn").addEventListener("click", startSearch);
  $("backToLobbyBtn").addEventListener("click", () => showView("lobby"));
  $("friendBtn").addEventListener("click", () => wsSend({ action: "friend_request" }));
  $("saveChatBtn").addEventListener("click", saveChatLocally);
  $("blockBtn").addEventListener("click", () => {
    if (!state.chatActive) return;
    wsSend({ action: "block" });
  });

  $("reportBtn").addEventListener("click", () => {
    if (!state.chatActive) return;
    $("reportDetailsInput").value = "";
    $("reportModal").classList.remove("hidden");
  });
  $("reportCancelBtn").addEventListener("click", () => $("reportModal").classList.add("hidden"));
  $("reportConfirmBtn").addEventListener("click", () => {
    wsSend({
      action: "report",
      reason: $("reportReasonSelect").value,
      details: $("reportDetailsInput").value.trim(),
    });
    $("reportModal").classList.add("hidden");
  });

  // Friends drawer
  $("friendsToggleBtn").addEventListener("click", () => {
    loadFriends();
    $("friendsDrawer").classList.toggle("hidden");
  });
  $("closeFriendsBtn").addEventListener("click", () => $("friendsDrawer").classList.add("hidden"));

  // Admin
  $("adminToggleBtn").addEventListener("click", openAdminView);
  $("adminBackBtn").addEventListener("click", () => {
    if (state.user?.verified) showView("lobby");
    else showView("landing");
  });
  $("adminLoginBtn").addEventListener("click", handleAdminLogin);
  $("adminPassInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") handleAdminLogin();
  });
  $("adminRefreshBtn").addEventListener("click", loadAdminOverview);
  $("adminTabIds").addEventListener("click", () => {
    state.adminTab = "ids";
    $("adminTabIds").classList.add("active");
    $("adminTabReports").classList.remove("active");
    $("adminIdsList").classList.remove("hidden");
    $("adminReportsList").classList.add("hidden");
  });
  $("adminTabReports").addEventListener("click", () => {
    state.adminTab = "reports";
    $("adminTabReports").classList.add("active");
    $("adminTabIds").classList.remove("active");
    $("adminReportsList").classList.remove("hidden");
    $("adminIdsList").classList.add("hidden");
  });

  bootstrap();
})();
