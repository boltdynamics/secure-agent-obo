// Numbat Bank SPA: OAuth 2.0 authorization code + PKCE, then chat with the agent.
// Tokens live in sessionStorage (per tab), so two tabs can be two different customers.
(() => {
  const C = window.NUMBAT;
  const $ = (id) => document.getElementById(id);
  const S = {
    get: (k) => { try { return sessionStorage.getItem(k); } catch { return null; } },
    set: (k, v) => { try { sessionStorage.setItem(k, v); } catch { /* private mode */ } },
    del: (k) => { try { sessionStorage.removeItem(k); } catch { /* ignore */ } },
  };
  let mode = "obo";
  let sessionId = S.get("session_id") || crypto.randomUUID().replaceAll("-", "");
  S.set("session_id", sessionId);

  // ------------------------------------------------------------ OAuth helpers
  const b64url = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const randomString = (n = 32) => b64url(crypto.getRandomValues(new Uint8Array(n)));
  const sha256 = async (s) => b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s)));
  const decode = (jwt) => { try { return JSON.parse(atob(jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))); } catch { return {}; } };

  async function login() {
    const verifier = randomString(48), state = randomString(16), nonce = randomString(16);
    S.set("pkce_verifier", verifier); S.set("oauth_state", state);
    const params = new URLSearchParams({
      response_type: "code", client_id: C.clientId, redirect_uri: `${C.webUrl}/callback`,
      scope: "openid profile agent:chat accounts:read transactions:read payments:write",
      state, nonce, code_challenge: await sha256(verifier), code_challenge_method: "S256",
    });
    location.assign(`${C.authUrl}/authorize?${params}`);
  }

  async function handleCallback() {
    const q = new URLSearchParams(location.search);
    if (!q.get("code") || q.get("state") !== S.get("oauth_state")) { history.replaceState({}, "", "/"); return; }
    const r = await fetch(`${C.authUrl}/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "authorization_code", code: q.get("code"), client_id: C.clientId,
        redirect_uri: `${C.webUrl}/callback`, code_verifier: S.get("pkce_verifier") || "",
      }),
    });
    const body = await r.json();
    S.del("pkce_verifier"); S.del("oauth_state");
    if (r.ok) S.set("access_token", body.access_token);
    else alertSys(`Login failed: ${body.error_description || body.error}`);
    history.replaceState({}, "", "/");
  }

  const token = () => S.get("access_token");
  function logout() { ["access_token", "session_id"].forEach(S.del); location.assign("/"); }

  // ------------------------------------------------------------ UI helpers
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  // Minimal, safe Markdown for model replies: **bold**, `code`, and "* " / "- " bullets.
  // Builds DOM nodes (never innerHTML), so model output can't inject markup.
  function renderMarkdown(parent, text) {
    const lines = String(text).replace(/\r/g, "").split("\n");
    lines.forEach((line, i) => {
      const bullet = line.match(/^\s*[*-]\s+(.*)$/);
      if (bullet) { parent.append("\u2022 "); line = bullet[1]; }
      for (const part of line.split(/(\*\*[^*]+\*\*|`[^`]+`)/)) {
        if (!part) continue;
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) parent.append(el("b", null, part.slice(2, -2)));
        else if (part.startsWith("`") && part.endsWith("`") && part.length > 2) parent.append(el("code", null, part.slice(1, -1)));
        else parent.append(part);
      }
      if (i < lines.length - 1) parent.append("\n");
    });
  }
  function addMsg(kind, text, meta) {
    const m = el("div", `msg ${kind}${kind === "bot" && mode === "admin" ? " admin" : ""}`);
    if (kind === "bot") renderMarkdown(m, text); else m.textContent = text;
    if (meta) m.append(el("span", "meta", meta));
    $("messages").append(m); $("messages").scrollTop = 1e9; return m;
  }
  const alertSys = (t) => addMsg("sys", t);

  function setMode(m) {
    mode = m;
    document.querySelectorAll(".seg button").forEach((b) => {
      const on = b.dataset.mode === m; b.classList.toggle("on", on); b.setAttribute("aria-checked", on);
    });
    $("mode").classList.toggle("unsafe", m === "admin");
    $("mode-badge").textContent = m === "admin" ? "Shared admin credential" : "On-behalf-of";
    $("mode-note").innerHTML = m === "admin"
      ? "The agent now calls the bank with the <b>back-office bank:admin</b> token. The bank can no longer tell which customer is asking."
      : "Every bank call carries a 5-minute token for <b>you</b>, with the agent recorded as the actor.";
  }

  function renderChecks(checks) {
    const ul = $("checks"); ul.replaceChildren();
    for (const c of checks || []) {
      const li = el("li"); li.append(el("span", null, c.check.replaceAll("_", " ")));
      const r = String(c.result);
      const cls = r === "pass" ? "" : r === "disabled" ? "off" : (r.startsWith("error") || r.startsWith("flagged")) ? "warn" : "bad";
      let label = r;
      if (c.check === "rate_limit") label = `${c.remaining}/${c.limit} left`;
      if (c.check === "token_budget") label = `${c.remaining.toLocaleString()} tokens left`;
      if (c.check.startsWith("model_armor") && c.filters?.length) label = `${r}: ${c.filters.join(", ")}`;
      li.append(el("span", `pill ${cls}`, label)); ul.append(li);
    }
  }

  function renderTrace(trace) {
    const box = $("trace"); box.replaceChildren();
    const calls = (trace || []).filter((t) => t.kind === "bank_call" || (t.kind === "credential" && t.error));
    if (!calls.length) { box.append(el("p", "muted", "The agent made no bank calls.")); return; }
    for (const t of calls) {
      if (t.kind === "credential") {
        const d = el("div", "call denied");
        d.append(el("b", null, "Token exchange refused")); d.append(el("div", "why", `${t.error}: ${t.description}`));
        box.append(d); continue;
      }
      const ok = typeof t.status === "number" && t.status < 300;
      const admin = t.as_sub === "numbat-backoffice";
      const d = el("div", `call ${ok ? "" : "denied"} ${admin ? "admin" : ""}`);
      const head = el("div"); head.append(el("code", null, `${t.method} ${t.path}`), " ", el("span", `pill ${ok ? "" : "bad"}`, String(t.status)));
      d.append(head);
      const kv = el("div", "kv");
      kv.append(el("span", null, "as (sub)"), el("span", null, t.as_sub || "-"));
      kv.append(el("span", null, "actor"), el("span", null, t.act ? t.act.sub : admin ? "none (shared secret)" : "-"));
      kv.append(el("span", null, "scope"), el("span", null, t.scope || "-"));
      d.append(kv);
      if (t.detail) d.append(el("div", "why", t.detail));
      box.append(d);
    }
  }

  function renderUsage(u) {
    if (!u) return;
    const pct = (a, b) => `${Math.min(100, (100 * a) / Math.max(1, b)).toFixed(1)}%`;
    $("bar-user").style.width = pct(u.user_tokens_used, u.user_token_budget);
    $("bar-global").style.width = pct(u.global_tokens_used, u.global_token_budget);
    $("txt-user").textContent = `${u.user_tokens_used.toLocaleString()} of ${u.user_token_budget.toLocaleString()}`;
    $("txt-global").textContent = `${u.global_tokens_used.toLocaleString()} of ${u.global_token_budget.toLocaleString()}`;
  }

  function renderPending(p) {
    const box = el("div", "pending");
    box.append(el("b", null, "Payment awaiting your confirmation"));
    box.append(el("div", null, `${p.amount.toFixed(2)} AUD from ${p.from_account} to ${p.to_account}${p.memo ? ` (${p.memo})` : ""}`));
    const row = el("div", "row");
    const yes = el("button", "primary", "Confirm"), no = el("button", "ghost", "Cancel");
    row.append(yes, no); box.append(row);
    yes.onclick = async () => {
      yes.disabled = no.disabled = true;
      const r = await api(`/api/transfers/${p.id}/confirm`, { method: "POST" });
      const b = await r.json();
      renderTrace(b.trace);
      if (b.status === "completed") box.replaceChildren(el("b", null, `Sent. Reference ${b.result.reference}. New balance ${b.result.new_balance.toFixed(2)} AUD.`));
      else box.replaceChildren(el("b", null, `The bank refused: ${b.result?.reason || b.detail || b.status}`));
    };
    no.onclick = () => box.replaceChildren(el("span", "muted", "Cancelled. Nothing was sent."));
    $("messages").append(box); $("messages").scrollTop = 1e9;
  }

  const api = (path, opts = {}) => fetch(`${C.agentUrl}${path}`, {
    ...opts, headers: { "Content-Type": "application/json", Authorization: `Bearer ${token()}`, ...(opts.headers || {}) },
  });

  async function send(text, quiet = false) {
    if (!quiet) addMsg("user", text);
    const typing = quiet ? null : addMsg("bot", "Thinking...");
    typing?.classList.add("typing");
    let r;
    try {
      r = await api("/api/chat", { method: "POST", body: JSON.stringify({
        message: text, session_id: sessionId, credential_mode: mode, relax_model_armor: $("relax").checked }) });
    } catch (e) { typing?.remove(); alertSys(`Network error: ${e.message}`); return 0; }
    typing?.remove();
    const b = await r.json().catch(() => ({}));
    if (r.status === 401) { alertSys("Your session expired. Sign in again."); setTimeout(logout, 1500); return r.status; }
    if (!r.ok) { if (!quiet) alertSys(`${r.status} ${b.error || ""}: ${b.message || b.detail || "request failed"}`); return r.status; }
    if (!quiet) {
      const relaxed = $("relax").checked ? " · Model Armor relaxed" : "";
      addMsg("bot", b.reply || "(no reply)", `${b.mode === "admin" ? "shared admin credential" : "OBO"} · ${b.tokens || 0} tokens${relaxed}`);
      (b.pending || []).forEach(renderPending);
      renderChecks(b.checks); renderTrace(b.trace);
    }
    renderUsage(b.usage);
    return r.status;
  }

  async function burst() {
    alertSys("Sending 15 requests in quick succession...");
    const results = await Promise.all(Array.from({ length: 15 }, () => send("What is my everyday balance?", true)));
    const ok = results.filter((s) => s === 200).length, limited = results.filter((s) => s === 429).length;
    alertSys(`${ok} answered, ${limited} rejected with 429 Too Many Requests. The limit is per customer, so other customers are unaffected.`);
  }

  // ------------------------------------------------------------ boot
  async function boot() {
    $("login").onclick = login;
    $("logout").onclick = logout;
    if (location.pathname === "/callback") await handleCallback();
    if (!token()) { $("signin").hidden = false; return; }

    const claims = decode(token());
    if (claims.exp * 1000 < Date.now()) { logout(); return; }
    $("who").hidden = false; $("app").hidden = false;
    $("who-name").textContent = claims.name || claims.sub;
    $("who-sub").textContent = `sub=${claims.sub} · ${claims.scope}`;
    $("who-avatar").textContent = (claims.name || claims.sub)[0].toUpperCase();
    $("user-token").textContent = JSON.stringify(claims, null, 2);

    const cfg = await fetch(`${C.agentUrl}/api/config`).then((r) => r.json()).catch(() => ({}));
    if (!cfg.unsafe_admin_mode_available) { $("admin-btn").disabled = true; $("admin-btn").title = "Disabled on this deployment"; }
    if (cfg.model_armor_relax_available) {
      $("relax-wrap").hidden = false;
      $("relax").onchange = () => {
        $("relax-wrap").classList.toggle("on", $("relax").checked);
        alertSys($("relax").checked
          ? "Model Armor relaxed: matches are logged and shown as flagged, but no longer blocked."
          : "Model Armor enforcing again: matches are blocked before the agent sees them.");
      };
    }
    document.querySelectorAll(".seg button").forEach((b) => (b.onclick = () => !b.disabled && setMode(b.dataset.mode)));
    document.querySelectorAll(".chip[data-p]").forEach((b) => (b.onclick = () => send(b.dataset.p)));
    $("burst").onclick = burst;
    $("composer").onsubmit = (e) => { e.preventDefault(); const v = $("input").value.trim(); if (v) { $("input").value = ""; send(v); } };
    addMsg("bot", `Hi ${claims.name?.split(" ")[0] || claims.sub}, I'm Numbat. Ask me about your accounts.`);
    api("/api/me/usage").then((r) => r.json()).then(renderUsage).catch(() => {});
  }
  boot();
})();
