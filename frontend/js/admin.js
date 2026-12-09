(function () {
  "use strict";

  const state = {
    activeTab: "inbox",
    sessions: [],
    selectedSessionId: null,
    selectedSessionDetail: null,
    sessionFilter: "all",
    sessionSearch: "",
    unanswered: [],
    policies: [],
    products: [],
    orders: [],
    supports: [],
    contextRules: { slang_abbreviations: {}, customer_personas: [], synonym_groups: [] },
    trainingSourceMessageId: null,
    trainingSourceQuestion: null,
    policyTierFilter: "all",
    systemPromptCache: "",
  };

  function $(id) {
    return document.getElementById(id);
  }

  function formatVnd(n) {
    const num = Number(n || 0);
    return isNaN(num) ? String(n || "") : num.toLocaleString("vi-VN") + "đ";
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    return d.toLocaleString("vi-VN", {
      hour: "2-digit",
      minute: "2-digit",
      day: "2-digit",
      month: "2-digit",
    });
  }

  function showToast(msg) {
    const el = $("admin-toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(function () {
      el.classList.add("hidden");
    }, 3200);
  }

  async function api(url, options = {}) {
    const controller = new AbortController();
    const timeoutMs = options.timeoutMs || 8000;
    const timer = setTimeout(function () {
      controller.abort();
    }, timeoutMs);
    try {
      const resp = await fetch(url, {
        headers: { "Content-Type": "application/json", ...(options.headers || {}) },
        signal: controller.signal,
        ...options,
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.message || "Lỗi HTTP " + resp.status);
      }
      return data;
    } catch (err) {
      if (err && err.name === "AbortError") {
        throw new Error("Máy chủ FastAPI chưa phản hồi kịp thời. Vui lòng thử làm mới lại.");
      }
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }

  function extractSuggestedKeywords(question) {
    const stop = new Set(["cho", "minh", "hoi", "shop", "ben", "co", "khong", "ko", "la", "gi", "the", "nao", "anh", "chi", "em", "voi", "nhe", "a", "duoc", "dc", "sieu", "thi", "dt"]);
    const words = String(question || "")
      .toLowerCase()
      .replace(/đ/g, "d")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9\s]/g, " ")
      .split(/\s+/)
      .filter((w) => w.length >= 2 && !stop.has(w));
    const phrases = [];
    for (let i = 0; i < words.length - 1; i++) {
      phrases.push(words[i] + " " + words[i + 1]);
    }
    const combined = [...new Set([...phrases.slice(0, 4), ...words.slice(0, 6)])];
    return combined.join(", ");
  }

  function stateLabel(st) {
    const map = {
      CONSULTING: { text: "AI tư vấn", cls: "pill-green" },
      CONSULT_CLARIFY: { text: "Làm rõ nhu cầu", cls: "pill-gray" },
      CONSULT_MISSING_FIELD: { text: "Thiếu dữ liệu SP", cls: "pill-amber" },
      CONSULT_SUGGEST_HANDOFF: { text: "Ngoài phạm vi FAQ", cls: "pill-red" },
      CONSULT_NO_BUDGET_MATCH: { text: "Vượt ngân sách", cls: "pill-amber" },
      CONSULT_MEDICAL_DISCLAIMER: { text: "Rào chắn y tế", cls: "pill-blue" },
      DRAFT_COLLECTING: { text: "Đang tạo đơn nháp", cls: "pill-blue" },
      DRAFT_READY: { text: "Đơn nháp chờ xác nhận", cls: "pill-blue" },
      ORDER_CONFIRMED: { text: "Đã xác nhận đơn", cls: "pill-green" },
      HANDOFF_SAVED: { text: "Chuyển nhân viên", cls: "pill-red" },
      STAFF_REPLY: { text: "Nhân viên đã phản hồi", cls: "pill-green" },
      HUMAN_TAKEOVER_WAITING: { text: "Chờ nhân viên", cls: "pill-red" },
      CONSULT_TRAINED: { text: "Đã bổ sung dữ liệu", cls: "pill-green" },
    };
    return map[st] || { text: st || "Khởi tạo", cls: "pill-gray" };
  }

  // ==================== TỔNG QUAN ====================
  async function loadOverview() {
    const data = await api("/api/v1/admin/overview");
    const m = data.metrics;
    $("kpi-sessions").textContent = m.total_sessions;
    $("kpi-sessions-sub").textContent = m.attention_sessions + " phiên cần chú ý";
    $("kpi-questions").textContent = m.total_user_questions;
    $("kpi-takeovers-sub").textContent = m.active_takeovers + " phiên đang tiếp quản";
    $("kpi-unanswered").textContent = m.unanswered_count;
    $("kpi-orders").textContent = m.total_orders;
    $("kpi-revenue-sub").textContent = "Doanh thu: " + formatVnd(m.revenue_vnd);
    $("kpi-knowledge").textContent = m.products_count + " SP";
    $("kpi-policies-sub").textContent =
      m.policies_count + " mục (C1: " + (m.tier1_count || 0) + " · C2: " + (m.tier2_count || 0) + " · C3: " + (m.tier3_count || 0) + ")";
    if ($("tier1-count-val")) $("tier1-count-val").textContent = (m.tier1_count || 0) + " câu";
    if ($("tier2-count-val")) $("tier2-count-val").textContent = (m.tier2_count || 0) + " câu";
    if ($("tier3-count-val")) $("tier3-count-val").textContent = (m.tier3_count || 0) + " câu";

    $("badge-inbox").textContent = m.total_sessions;
    $("badge-unanswered").textContent = m.unanswered_count;
    $("badge-orders").textContent = m.total_orders + m.open_support_count;

    const modeTxt =
      data.system.orchestrator_mode === "n8n_webhook"
        ? "Điều phối: n8n + Google Gemini"
        : "Điều phối: Local Engine (" + data.system.storage_mode.split(" ")[0] + ")";
    if ($("engine-pill-text")) {
      $("engine-pill-text").textContent = modeTxt;
    } else if ($("engine-pill")) {
      $("engine-pill").textContent = modeTxt;
    }
  }

  // ==================== TAB 1: HỘI THOẠI & LIVE TAKEOVER ====================
  async function loadSessions() {
    const data = await api("/api/v1/admin/sessions");
    state.sessions = data.sessions || [];
    renderSessionList();
  }

  function renderSessionList() {
    const box = $("session-list");
    const q = state.sessionSearch.toLowerCase();
    const filtered = state.sessions.filter(function (s) {
      if (state.sessionFilter === "attention" && !s.needs_attention) return false;
      if (state.sessionFilter === "takeover" && !s.human_takeover) return false;
      if (state.sessionFilter === "order" && !s.draft_status) return false;
      if (q) {
        const hay = [s.session_id, s.last_user_message, s.customer_name, s.customer_phone, s.order_id]
          .filter(Boolean)
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    box.innerHTML = "";
    if (!filtered.length) {
      box.innerHTML = '<p class="muted-text" style="padding:16px;text-align:center;">Không có phiên hội thoại khớp bộ lọc.</p>';
      return;
    }

    filtered.forEach(function (s) {
      const item = document.createElement("div");
      item.className = "session-item" + (s.session_id === state.selectedSessionId ? " active" : "");
      const stInfo = stateLabel(s.last_business_state);
      const titleName = s.customer_name
        ? s.customer_name + (s.customer_phone ? " · " + s.customer_phone : "")
        : "Khách #" + s.session_id.slice(0, 8);

      const badgesHtml = [];
      if (s.human_takeover) {
        badgesHtml.push('<span class="pill pill-green">Đang tiếp quản</span>');
      } else {
        badgesHtml.push('<span class="pill ' + stInfo.cls + '">' + stInfo.text + "</span>");
      }
      if (s.user_question_count > 0) {
        badgesHtml.push('<span class="pill pill-gray">' + s.user_question_count + " lượt</span>");
      }
      if (s.order_id) {
        badgesHtml.push('<span class="pill pill-blue">' + s.order_id + "</span>");
      }

      item.innerHTML =
        '<div class="sess-top">' +
        "<span>" + escapeHtml(titleName) + "</span>" +
        '<span class="muted-text" style="font-weight:400;font-size:0.72rem;">' + formatTime(s.last_active_at) + "</span>" +
        "</div>" +
        '<div class="sess-preview">' + escapeHtml(s.last_user_message || s.last_message_preview || "(Phiên mới chưa có tin nhắn)") + "</div>" +
        '<div class="sess-badges">' + badgesHtml.join("") + "</div>";

      item.addEventListener("click", function () {
        selectSession(s.session_id);
      });
      box.appendChild(item);
    });
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function selectSession(sessionId) {
    state.selectedSessionId = sessionId;
    renderSessionList();
    try {
      const detail = await api("/api/v1/admin/sessions/" + encodeURIComponent(sessionId));
      state.selectedSessionDetail = detail;
      renderSelectedConversation(detail);
    } catch (err) {
      showToast("Không thể tải hội thoại: " + err.message);
    }
  }

  function renderSelectedConversation(detail) {
    $("conv-empty").classList.add("hidden");
    $("conv-active").classList.remove("hidden");

    const sess = detail.session;
    const draft = detail.draft_order;
    const isTakeover = Boolean(sess.human_takeover);

    $("conv-title").textContent =
      (draft && draft.customer_name ? draft.customer_name + " — " : "") + "Phiên #" + sess.session_id.slice(0, 8);
    $("conv-subtitle").textContent =
      "Mã phiên: " + sess.session_id + " · Cập nhật: " + formatTime(sess.last_active_at);

    const badge = $("conv-mode-badge");
    const btnToggle = $("btn-toggle-takeover");
    if (isTakeover) {
      badge.className = "mode-status-badge human";
      badge.textContent = "Chế độ: Nhân viên tiếp quản";
      btnToggle.textContent = "Bật lại AI tự động";
    } else {
      badge.className = "mode-status-badge ai";
      badge.textContent = "Chế độ: AI tự động";
      btnToggle.textContent = "Tiếp quản hội thoại";
    }

    const msgContainer = $("conv-messages");
    msgContainer.innerHTML = "";
    const msgs = detail.messages || [];
    if (!msgs.length) {
      msgContainer.innerHTML = '<p class="muted-text" style="text-align:center;margin-top:30px;">Khách hàng chưa gửi tin nhắn trong phiên này.</p>';
    } else {
      msgs.forEach(function (m) {
        const wrap = document.createElement("div");
        wrap.className = "adm-msg " + m.role;

        if (m.role !== "system_notice") {
          const roleTag = document.createElement("div");
          roleTag.className = "adm-role-tag";
          if (m.role === "user") {
            roleTag.textContent = "Khách hàng · " + formatTime(m.created_at);
          } else if (m.role === "staff") {
            roleTag.textContent = "Nhân viên quản trị · " + formatTime(m.created_at);
          } else {
            const st = stateLabel(m.business_state);
            roleTag.innerHTML =
              "Trợ lý AI · " +
              formatTime(m.created_at) +
              ' <span class="pill ' +
              st.cls +
              '">' +
              escapeHtml(st.text) +
              "</span>";
          }
          wrap.appendChild(roleTag);
        }

        const bubble = document.createElement("div");
        bubble.className = "adm-bubble";
        bubble.textContent = m.content;
        wrap.appendChild(bubble);

        if (Array.isArray(m.images) && m.images.length > 0) {
          const imgGrid = document.createElement("div");
          imgGrid.className = "adm-msg-images";
          m.images.forEach(function (im) {
            if (!im || !im.url) return;
            const link = document.createElement("a");
            link.href = im.url;
            link.target = "_blank";
            link.rel = "noopener";
            link.className = "adm-img-link";
            link.title = (im.title || "Xem ảnh gốc") + " (Bấm để mở tab mới)";

            const thumb = document.createElement("img");
            thumb.src = im.url;
            thumb.alt = im.title || "Hình ảnh đính kèm";
            thumb.loading = "lazy";
            link.appendChild(thumb);
            imgGrid.appendChild(link);
          });
          wrap.appendChild(imgGrid);
        }

        if (m.role === "user") {
          const trainBtn = document.createElement("button");
          trainBtn.type = "button";
          trainBtn.className = "train-inline-btn";
          trainBtn.textContent = "Bổ sung vào kho tri thức";
          trainBtn.addEventListener("click", function () {
            openPolicyModalFromQuestion(m.content, m.id || null);
          });
          wrap.appendChild(trainBtn);
        }

        msgContainer.appendChild(wrap);
      });
      msgContainer.scrollTop = msgContainer.scrollHeight;
    }

    const insp = $("inspector-content");
    const blocks = [];
    blocks.push(
      '<div class="info-kv">' +
        "<strong>Trạng thái phiên:</strong> " + escapeHtml(sess.status) + "<br/>" +
        "<strong>Chế độ xử lý:</strong> " + (isTakeover ? "Nhân viên trực tiếp" : "AI tự động") + "<br/>" +
        "<strong>Khởi tạo:</strong> " + formatTime(sess.created_at) +
      "</div>"
    );

    if (draft) {
      const itemsHtml = (draft.items || [])
        .map(function (it) {
          return "- [" + escapeHtml(it.product_code) + "] " + escapeHtml(it.product_name) + " × " + it.qty + " = " + formatVnd(it.line_total_vnd);
        })
        .join("<br/>");
      blocks.push(
        '<div class="info-kv">' +
          "<strong>Đơn hàng nháp (v" + draft.version + " · " + escapeHtml(draft.status) + ")</strong><br/>" +
          (draft.order_id ? "Mã đơn dự kiến: <code>" + escapeHtml(draft.order_id) + "</code><br/>" : "") +
          "Người nhận: " + escapeHtml(draft.customer_name || "Chưa có") + "<br/>" +
          "Điện thoại: " + escapeHtml(draft.customer_phone || "Chưa có") + "<br/>" +
          "Địa chỉ: " + escapeHtml(draft.shipping_address || "Chưa có") + "<br/>" +
          '<hr style="margin:7px 0;border:none;border-top:1px solid #e2e8e5;"/>' +
          (itemsHtml || "Chưa có sản phẩm") + "<br/>" +
          "<strong>Tạm tính: " + formatVnd(draft.total_vnd) + "</strong>" +
        "</div>"
      );
    } else {
      blocks.push('<div class="info-kv muted-text">Phiên này chưa có đơn hàng nháp.</div>');
    }
    insp.innerHTML = blocks.join("");
  }

  // ==================== TAB 2: HUẤN LUYỆN & PROMPT AI ====================
  async function loadTrainingData() {
    const [unansRes, polRes, rulesRes] = await Promise.all([
      api("/api/v1/admin/unanswered"),
      api("/api/v1/admin/policies"),
      api("/api/v1/admin/context-rules"),
    ]);
    state.unanswered = unansRes.items || [];
    state.policies = polRes.policies || [];
    state.contextRules = rulesRes.rules || { slang_abbreviations: {}, customer_personas: [] };
    renderUnansweredTable();
    renderPoliciesTable();
    renderContextRules();
    if (!state.systemPromptCache) {
      loadPromptSpec();
    }
  }

  async function loadPromptSpec() {
    try {
      const spec = await api("/api/v1/admin/prompt-spec");
      state.systemPromptCache = spec.system_prompt || "";
      if ($("system-prompt-pre")) $("system-prompt-pre").textContent = state.systemPromptCache;
      if ($("sample-xml-pre")) $("sample-xml-pre").textContent = spec.sample_xml_input || "";
    } catch (_) {
    }
  }

  function renderUnansweredTable() {
    const tb = $("unanswered-tbody");
    tb.innerHTML = "";
    if (!state.unanswered.length) {
      tb.innerHTML = '<tr><td colspan="5" class="muted-text" style="text-align:center;padding:20px;">Hiện chưa có câu hỏi nào thiếu dữ liệu cần bổ sung.</td></tr>';
      return;
    }
    state.unanswered.forEach(function (item) {
      const tr = document.createElement("tr");
      const st = stateLabel(item.business_state);
      tr.innerHTML =
        "<td>" + formatTime(item.created_at) + "</td>" +
        "<td><strong>" + escapeHtml(item.question) + "</strong></td>" +
        '<td><span class="pill ' + st.cls + '">' + escapeHtml(st.text) + "</span></td>" +
        '<td class="muted-text">' + escapeHtml((item.bot_reply || "").slice(0, 140)) + "...</td>" +
        '<td style="white-space:nowrap;">' +
          '<button type="button" class="btn btn-primary btn-sm btn-train-gap">Huấn luyện</button> ' +
          '<button type="button" class="btn btn-ghost btn-sm btn-open-sess">Xem phiên</button> ' +
          '<button type="button" class="btn btn-ghost btn-sm btn-dismiss-gap">Đã xử lý</button>' +
        "</td>";
      tr.querySelector(".btn-train-gap").addEventListener("click", function () {
        openPolicyModalFromQuestion(item.question, item.id);
      });
      tr.querySelector(".btn-open-sess").addEventListener("click", function () {
        switchTab("inbox");
        selectSession(item.session_id);
      });
      tr.querySelector(".btn-dismiss-gap").addEventListener("click", async function () {
        try {
          await api("/api/v1/admin/unanswered/" + encodeURIComponent(item.id) + "/resolve", { method: "POST" });
          showToast("Đã đánh dấu hoàn tất câu hỏi.");
          await loadTrainingData();
          await loadOverview();
        } catch (err) {
          showToast(err.message);
        }
      });
      tb.appendChild(tr);
    });
  }

  function renderPoliciesTable() {
    const tb = $("policies-tbody");
    tb.innerHTML = "";
    const t1 = state.policies.filter((x) => String(x.priority_tier || "2") === "1").length;
    const t2 = state.policies.filter((x) => String(x.priority_tier || "2") === "2").length;
    const t3 = state.policies.filter((x) => String(x.priority_tier || "2") === "3").length;
    if ($("tier1-count-val")) $("tier1-count-val").textContent = t1 + " câu";
    if ($("tier2-count-val")) $("tier2-count-val").textContent = t2 + " câu";
    if ($("tier3-count-val")) $("tier3-count-val").textContent = t3 + " câu";

    const filtered = state.policies.filter(function (p) {
      if (state.policyTierFilter === "all") return true;
      return String(p.priority_tier || "2") === state.policyTierFilter;
    });

    filtered.forEach(function (p) {
      const tierStr = String(p.priority_tier || "2");
      const hits = Number(p.hit_count || 0);
      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td style='white-space:nowrap;'>" +
          '<select class="status-select tier-quick-select">' +
            '<option value="1"' + (tierStr === "1" ? " selected" : "") + ">Cấp 1 (Hàng đầu)</option>" +
            '<option value="2"' + (tierStr === "2" ? " selected" : "") + ">Cấp 2 (Ngữ cảnh)</option>" +
            '<option value="3"' + (tierStr === "3" ? " selected" : "") + ">Cấp 3 (Ít gặp)</option>" +
          "</select><br/>" +
          "<code style='font-size:0.71rem;color:#64748b;'>" + escapeHtml(p.policy_id) + "</code>" +
          (hits > 0 ? ' <span class="pill pill-blue" style="font-size:0.67rem;">' + hits + " lượt</span>" : "") +
        "</td>" +
        "<td><strong>" + escapeHtml(p.title) + "</strong><br/><span class='muted-text' style='font-size:0.74rem;'>Từ khóa: " + escapeHtml(p.keywords) + "</span></td>" +
        "<td>" + escapeHtml((p.content || "").slice(0, 150)) + (p.content && p.content.length > 150 ? "..." : "") + "</td>" +
        '<td style="white-space:nowrap;">' +
          '<button type="button" class="btn btn-ghost btn-sm btn-edit-pol">Sửa</button> ' +
          '<button type="button" class="btn btn-danger btn-sm btn-del-pol">Xóa</button>' +
        "</td>";

      tr.querySelector(".tier-quick-select").addEventListener("change", async function (e) {
        const nextTier = Number(e.target.value);
        try {
          await api("/api/v1/admin/policies/" + encodeURIComponent(p.policy_id) + "/tier", {
            method: "PATCH",
            body: JSON.stringify({ priority_tier: nextTier }),
          });
          showToast("Đã chuyển " + p.policy_id + " sang Cấp " + nextTier + ".");
          await loadTrainingData();
          await loadOverview();
        } catch (err) {
          showToast(err.message);
        }
      });

      tr.querySelector(".btn-edit-pol").addEventListener("click", function () {
        openPolicyModalForEdit(p);
      });
      tr.querySelector(".btn-del-pol").addEventListener("click", async function () {
        if (!confirm("Xác nhận xóa mục chính sách/FAQ [" + p.policy_id + "]?")) return;
        try {
          await api("/api/v1/admin/policies/" + encodeURIComponent(p.policy_id), { method: "DELETE" });
          showToast("Đã xóa mục " + p.policy_id + ".");
          await loadTrainingData();
          await loadOverview();
        } catch (err) {
          showToast(err.message);
        }
      });
      tb.appendChild(tr);
    });
  }

  function renderContextRules() {
    const slangBox = $("slang-tags");
    slangBox.innerHTML = "";
    const slangMap = state.contextRules.slang_abbreviations || {};
    Object.keys(slangMap).forEach(function (k) {
      const chip = document.createElement("span");
      chip.className = "slang-chip";
      chip.innerHTML = "<strong>" + escapeHtml(k) + "</strong> = " + escapeHtml(slangMap[k]) + ' <button type="button" title="Xóa">×</button>';
      chip.querySelector("button").addEventListener("click", async function () {
        const nextMap = { ...slangMap };
        delete nextMap[k];
        await saveContextRules(nextMap);
      });
      slangBox.appendChild(chip);
    });

    const pBox = $("personas-list");
    pBox.innerHTML = "";
    (state.contextRules.customer_personas || []).forEach(function (p) {
      const div = document.createElement("div");
      div.className = "persona-card";
      div.innerHTML =
        "<strong>" + escapeHtml(p.description || p.persona_id) + "</strong><br/>" +
        "<span class='muted-text'>Cụm nhận diện:</span> " + escapeHtml((p.triggers || []).join(", ")) + "<br/>" +
        "<span style='color:#075b3d;font-weight:600;'>Nhóm sản phẩm:</span> " + escapeHtml(p.mapped_keywords || "");
      pBox.appendChild(div);
    });
  }

  async function saveContextRules(newSlangMap) {
    try {
      const res = await api("/api/v1/admin/context-rules", {
        method: "PUT",
        body: JSON.stringify({
          slang_abbreviations: newSlangMap,
          customer_personas: state.contextRules.customer_personas || [],
          synonym_groups: state.contextRules.synonym_groups || null,
        }),
      });
      state.contextRules = res.rules;
      renderContextRules();
      showToast("Đã cập nhật từ điển viết tắt.");
    } catch (err) {
      showToast(err.message);
    }
  }

  function openPolicyModalFromQuestion(questionText, sourceMessageId) {
    state.trainingSourceMessageId = sourceMessageId || null;
    state.trainingSourceQuestion = questionText || null;
    $("policy-modal-title").textContent = "Bổ sung Tri thức từ Câu hỏi Khách hàng";
    $("policy-modal-hint").textContent = 'Câu hỏi gốc: "' + questionText + '" — Dữ liệu lưu sẽ đồng bộ ngay sang PostgreSQL và CSV.';
    const randSuffix = Math.floor(100 + Math.random() * 899);
    $("pol-id").value = "POL_FAQ_" + randSuffix;
    $("pol-id").readOnly = false;
    $("pol-topic").value = "customer_faq";
    if ($("pol-tier")) $("pol-tier").value = "1";
    $("pol-title").value = questionText.slice(0, 120);
    $("pol-keywords").value = extractSuggestedKeywords(questionText);
    $("pol-content").value = "";
    $("policy-modal").classList.remove("hidden");
    $("pol-content").focus();
  }

  function openPolicyModalForEdit(pol) {
    state.trainingSourceMessageId = null;
    state.trainingSourceQuestion = null;
    $("policy-modal-title").textContent = pol ? "Chỉnh sửa Chính sách / FAQ" : "Thêm Chính sách / FAQ mới";
    $("policy-modal-hint").textContent = "Nội dung cập nhật sẽ có hiệu lực ngay ở lượt tra cứu kế tiếp.";
    $("pol-id").value = pol ? pol.policy_id : "POL_FAQ_" + Math.floor(100 + Math.random() * 899);
    $("pol-id").readOnly = Boolean(pol);
    $("pol-topic").value = pol ? pol.topic : "faq";
    if ($("pol-tier")) $("pol-tier").value = pol ? String(pol.priority_tier || "2") : "1";
    $("pol-title").value = pol ? pol.title : "";
    $("pol-keywords").value = pol ? pol.keywords : "";
    $("pol-content").value = pol ? pol.content : "";
    $("policy-modal").classList.remove("hidden");
  }

  // ==================== TAB 3: SẢN PHẨM ====================
  async function loadProducts() {
    const data = await api("/api/v1/admin/products");
    state.products = data.products || [];
    renderProductsTable();
  }

  function renderProductsTable() {
    const tb = $("products-tbody");
    const q = ($("product-search").value || "").trim().toLowerCase();
    const list = state.products.filter(function (p) {
      if (!q) return true;
      return [p.product_code, p.product_name, p.category, p.keywords].join(" ").toLowerCase().includes(q);
    });
    tb.innerHTML = "";
    list.forEach(function (p) {
      const inStock = String(p.in_stock || "").toUpperCase() === "TRUE";
      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td>" + (p.image_url ? '<img class="prod-thumb" src="' + escapeHtml(p.image_url) + '" alt="" />' : "—") + "</td>" +
        "<td><strong><code>" + escapeHtml(p.product_code) + "</code></strong></td>" +
        "<td><strong>" + escapeHtml(p.product_name) + "</strong><br/><span class='muted-text' style='font-size:0.74rem;'>" + escapeHtml(p.category) + " · " + escapeHtml(p.unit) + "</span></td>" +
        "<td><strong>" + formatVnd(p.price_vnd) + "</strong></td>" +
        "<td>" +
          '<button type="button" class="btn btn-sm ' + (inStock ? "btn-outline" : "btn-danger") + ' btn-toggle-stock">' +
          (inStock ? "Còn hàng" : "Tạm hết") +
          "</button>" +
        "</td>" +
        "<td class='muted-text' style='font-size:0.76rem;max-width:280px;'>" + escapeHtml(p.keywords) + "</td>" +
        '<td><button type="button" class="btn btn-ghost btn-sm btn-edit-prod">Chỉnh sửa</button></td>';

      tr.querySelector(".btn-toggle-stock").addEventListener("click", async function () {
        try {
          await api("/api/v1/admin/products", {
            method: "POST",
            body: JSON.stringify({
              ...p,
              price_vnd: Number(p.price_vnd || 0),
              in_stock: !inStock,
            }),
          });
          showToast("Đã cập nhật tồn kho mã " + p.product_code + ".");
          await loadProducts();
        } catch (err) {
          showToast(err.message);
        }
      });

      tr.querySelector(".btn-edit-prod").addEventListener("click", function () {
        openProductModal(p);
      });
      tb.appendChild(tr);
    });
  }

  function openProductModal(p) {
    $("product-modal-title").textContent = p
      ? "Chỉnh sửa sản phẩm [" + p.product_code + "]"
      : "Thêm sản phẩm mới";
    $("prod-code").value = p ? p.product_code : "";
    $("prod-code").readOnly = Boolean(p);
    $("prod-category").value = p ? p.category : "Yến chưng DTNest";
    $("prod-price").value = p ? Number(p.price_vnd || 0) : 50000;
    $("prod-name").value = p ? p.product_name : "";
    $("prod-unit").value = p ? p.unit : "Hũ 70ml";
    $("prod-pack").value = p ? p.pack_spec || "" : "";
    $("prod-stock").checked = p ? String(p.in_stock || "").toUpperCase() === "TRUE" : true;
    $("prod-keywords").value = p ? p.keywords || "" : "";
    $("prod-ingredients").value = p ? p.ingredients || "" : "";
    $("prod-benefits").value = p ? p.published_benefits || "" : "";
    $("prod-usage").value = p ? p.usage_guide || "" : "";
    $("prod-storage").value = p ? p.storage_guide || "" : "";
    $("product-modal").classList.remove("hidden");
  }

  // ==================== TAB 4: ĐƠN HÀNG & HỖ TRỢ ====================
  async function loadOrdersAndSupport() {
    const [ordRes, supRes] = await Promise.all([
      api("/api/v1/admin/orders"),
      api("/api/v1/admin/support"),
    ]);
    state.orders = ordRes.orders || [];
    state.supports = supRes.support_requests || [];
    renderOrdersTable();
    renderSupportTable();
  }

  function renderOrdersTable() {
    const tb = $("orders-tbody");
    tb.innerHTML = "";
    if (!state.orders.length) {
      tb.innerHTML = '<tr><td colspan="7" class="muted-text" style="text-align:center;padding:18px;">Chưa có đơn đặt hàng nào được xác nhận.</td></tr>';
      return;
    }
    const statuses = ["NEW", "CONFIRMED", "SHIPPING", "COMPLETED", "CANCELLED"];
    state.orders.forEach(function (o) {
      const curr = (o.order_status || "NEW").toUpperCase();
      const opts = statuses
        .map((st) => '<option value="' + st + '"' + (st === curr ? " selected" : "") + ">" + st + "</option>")
        .join("");
      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td><strong><code>" + escapeHtml(o.order_id) + "</code></strong></td>" +
        "<td>" + formatTime(o.created_at) + "</td>" +
        "<td><strong>" + escapeHtml(o.customer_name) + "</strong><br/>" + escapeHtml(o.customer_phone) + "</td>" +
        "<td>" + escapeHtml(o.shipping_address) + "</td>" +
        "<td style='max-width:280px;font-size:0.78rem;'>" + escapeHtml(o.items_summary) + "</td>" +
        "<td><strong>" + formatVnd(o.total_vnd) + "</strong></td>" +
        '<td><select class="status-select">' + opts + "</select></td>";

      tr.querySelector("select").addEventListener("change", async function (e) {
        try {
          await api("/api/v1/admin/orders/" + encodeURIComponent(o.order_id), {
            method: "PATCH",
            body: JSON.stringify({ order_status: e.target.value }),
          });
          showToast("Đã cập nhật đơn " + o.order_id + " sang " + e.target.value + ".");
          await loadOverview();
        } catch (err) {
          showToast(err.message);
        }
      });
      tb.appendChild(tr);
    });
  }

  function renderSupportTable() {
    const tb = $("support-tbody");
    tb.innerHTML = "";
    if (!state.supports.length) {
      tb.innerHTML = '<tr><td colspan="7" class="muted-text" style="text-align:center;padding:18px;">Chưa có phiếu yêu cầu hỗ trợ nào.</td></tr>';
      return;
    }
    const statuses = ["NEW", "IN_PROGRESS", "RESOLVED"];
    state.supports.forEach(function (s) {
      const curr = (s.status || "NEW").toUpperCase();
      const opts = statuses
        .map((st) => '<option value="' + st + '"' + (st === curr ? " selected" : "") + ">" + st + "</option>")
        .join("");
      const rawSummary = String(s.reason_summary || "");
      const uploadMatch = rawSummary.match(/\/uploads\/[A-Za-z0-9_.-]+/);
      const evidenceBadgeHtml = uploadMatch
        ? '<div style="margin-top:5px;"><a href="' +
          escapeHtml(uploadMatch[0]) +
          '" target="_blank" rel="noopener" class="pill pill-green" style="text-decoration:none;display:inline-flex;align-items:center;gap:4px;">📷 Xem ảnh đối chứng</a></div>'
        : "";
      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td><strong><code>" + escapeHtml(s.support_id) + "</code></strong></td>" +
        "<td>" + formatTime(s.created_at) + "</td>" +
        '<td><span class="pill pill-amber">' + escapeHtml(s.trigger_type) + "</span></td>" +
        "<td>" + escapeHtml(s.customer_contact || "—") + "</td>" +
        "<td>" + escapeHtml(rawSummary) + evidenceBadgeHtml + "</td>" +
        '<td><button type="button" class="btn btn-ghost btn-sm btn-jump-chat">Mở phiên</button></td>' +
        '<td><select class="status-select">' + opts + "</select></td>";

      tr.querySelector(".btn-jump-chat").addEventListener("click", function () {
        if (s.session_id) {
          switchTab("inbox");
          selectSession(s.session_id);
        }
      });
      tr.querySelector("select").addEventListener("change", async function (e) {
        try {
          await api("/api/v1/admin/support/" + encodeURIComponent(s.support_id), {
            method: "PATCH",
            body: JSON.stringify({ status: e.target.value }),
          });
          showToast("Đã cập nhật phiếu " + s.support_id + " sang " + e.target.value + ".");
          await loadOverview();
        } catch (err) {
          showToast(err.message);
        }
      });
      tb.appendChild(tr);
    });
  }

  // ==================== SỰ KIỆN GIAO DIỆN ====================
  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".tab-btn").forEach(function (btn) {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach(function (panel) {
      panel.classList.toggle("active", panel.id === "tab-" + tabName);
    });
    if (tabName === "training") loadTrainingData();
    if (tabName === "products") loadProducts();
    if (tabName === "orders") loadOrdersAndSupport();
  }

  document.querySelectorAll(".tab-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      switchTab(btn.dataset.tab);
    });
  });

  if ($("btn-toggle-prompt-view")) {
    $("btn-toggle-prompt-view").addEventListener("click", function () {
      const box = $("prompt-spec-container");
      box.classList.toggle("hidden");
      if (!box.classList.contains("hidden") && !state.systemPromptCache) {
        loadPromptSpec();
      }
    });
  }

  if ($("btn-copy-system-prompt")) {
    $("btn-copy-system-prompt").addEventListener("click", async function () {
      if (!state.systemPromptCache) await loadPromptSpec();
      if (!state.systemPromptCache) return;
      try {
        await navigator.clipboard.writeText(state.systemPromptCache);
        showToast("Đã sao chép System Prompt 10 mục vào bộ nhớ tạm.");
      } catch (_) {
        showToast("Không thể sao chép tự động, vui lòng bôi đen trong khung xem.");
      }
    });
  }

  if ($("tier-filters")) {
    $("tier-filters").addEventListener("click", function (e) {
      const pill = e.target.closest(".filter-pill");
      if (!pill) return;
      state.policyTierFilter = pill.dataset.tier;
      document.querySelectorAll("#tier-filters .filter-pill").forEach((p) => p.classList.toggle("active", p === pill));
      renderPoliciesTable();
    });
  }

  $("session-filters").addEventListener("click", function (e) {
    const pill = e.target.closest(".filter-pill");
    if (!pill) return;
    state.sessionFilter = pill.dataset.filter;
    document.querySelectorAll("#session-filters .filter-pill").forEach((p) => p.classList.toggle("active", p === pill));
    renderSessionList();
  });

  $("session-search").addEventListener("input", function (e) {
    state.sessionSearch = e.target.value.trim();
    renderSessionList();
  });

  $("product-search").addEventListener("input", renderProductsTable);

  $("btn-toggle-takeover").addEventListener("click", async function () {
    if (!state.selectedSessionId || !state.selectedSessionDetail) return;
    const nextEnabled = !Boolean(state.selectedSessionDetail.session.human_takeover);
    try {
      await api("/api/v1/admin/sessions/" + encodeURIComponent(state.selectedSessionId) + "/takeover", {
        method: "POST",
        body: JSON.stringify({ enabled: nextEnabled }),
      });
      showToast(nextEnabled ? "Đã chuyển sang chế độ nhân viên tiếp quản." : "Đã kích hoạt lại Trợ lý AI tự động.");
      await selectSession(state.selectedSessionId);
      await loadSessions();
      await loadOverview();
    } catch (err) {
      showToast(err.message);
    }
  });

  async function submitAdminReply() {
    if (!state.selectedSessionId) return;
    const input = $("admin-reply-input");
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    try {
      await api("/api/v1/admin/sessions/" + encodeURIComponent(state.selectedSessionId) + "/reply", {
        method: "POST",
        body: JSON.stringify({
          message: text,
          enable_takeover: $("chk-auto-takeover").checked,
        }),
      });
      await selectSession(state.selectedSessionId);
      await loadSessions();
      await loadOverview();
    } catch (err) {
      showToast(err.message);
    }
  }

  function buildCnvQuickMacroText(macroKey) {
    const draft = (state.selectedSessionDetail && state.selectedSessionDetail.draft_order) || null;
    const custName = draft && draft.customer_name ? "anh/chị " + draft.customer_name : "anh/chị";
    const orderCode = draft && draft.order_id ? draft.order_id : "[Mã đơn]";
    const templates = {
      "/chao":
        "Dạ em chào " + custName + " ạ. Cảm ơn " + custName + " đã liên hệ Siêu thị DT. " +
        "Anh/chị đang cần tham khảo dòng Yến sào chưng sẵn, Rong nho hữu cơ Okinawa hay Hộp quà biếu để em tư vấn chi tiết ạ?",
      "/baogia":
        "Dạ sản phẩm trên hiện có giá bán lẻ niêm yết chính hãng từ nhà máy, hỗ trợ mở hộp đồng kiểm khi nhận hàng ạ. " +
        "Anh/chị dự định lấy số lượng bao nhiêu để em ghi nhận đơn nháp giúp mình ạ?",
      "/hethang":
        "Dạ rất tiếc sản phẩm " + custName + " hỏi hiện đang tạm hết hàng ạ. " +
        "Em có thể gợi ý sản phẩm tương tự cùng dòng đang còn hàng, hoặc anh/chị để lại số điện thoại để bên em thông báo ngay khi có lô mới ạ.",
      "/chedat":
        "Dạ sản phẩm bên em sử dụng sợi tổ yến Khánh Hòa chế biến trên dây chuyền đạt chuẩn ISO 22000 và HACCP, hỗ trợ đổi trả trong 48h nếu có lỗi bao bì. " +
        "Nếu mua dùng hằng ngày tiết kiệm hơn, anh/chị có thể tham khảo dòng KhaNest (từ 37.000đ/hũ) hoặc quy cách Lốc 6 hũ ạ.",
      "/khieunai":
        "Dạ em thành thật xin lỗi " + custName + " về sự cố vừa gặp phải ạ. " +
        "Theo chính sách đổi trả 48h, bên em hỗ trợ đổi mới 1-1 miễn phí hoặc hoàn tiền 100% đối với sản phẩm lỗi. Anh/chị vui lòng gửi giúp em hình ảnh thực tế kiện hàng để chuyên viên xử lý ngay trong 15–30 phút ạ.",
      "/chotdon":
        "Dạ Siêu thị DT xác nhận đơn hàng " + orderCode + " của " + custName + " đã được ghi nhận. " +
        "Đơn hàng dự kiến giao trong 2–4 giờ (nội thành Nha Trang) hoặc 2–4 ngày làm việc (toàn quốc), anh/chị được kiểm tra hàng trước khi thanh toán ạ.",
      "/camon":
        "Dạ Siêu thị DT cảm ơn " + custName + " đã tin tưởng lựa chọn sản phẩm của D&T Group Khánh Hòa. " +
        "Chúc anh/chị và gia đình nhiều sức khỏe, khi cần hỗ trợ thêm anh/chị cứ nhắn lại cho bên em ạ.",
    };
    return templates[macroKey] || "";
  }

  if ($("cnv-quick-macros")) {
    $("cnv-quick-macros").addEventListener("click", function (e) {
      const btn = e.target.closest(".macro-chip");
      if (!btn) return;
      const tpl = buildCnvQuickMacroText(btn.dataset.macro);
      if (!tpl) return;
      const input = $("admin-reply-input");
      input.value = tpl;
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    });
  }

  $("admin-reply-form").addEventListener("submit", function (e) {
    e.preventDefault();
    submitAdminReply();
  });

  $("admin-reply-input").addEventListener("keydown", function (e) {
    if ((e.key === " " || e.key === "Tab") && !e.shiftKey) {
      const val = e.target.value.trim().toLowerCase();
      const tpl = buildCnvQuickMacroText(val);
      if (tpl) {
        e.preventDefault();
        e.target.value = tpl;
        e.target.setSelectionRange(tpl.length, tpl.length);
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submitAdminReply();
    }
  });

  $("btn-new-policy").addEventListener("click", function () {
    openPolicyModalForEdit(null);
  });

  $("btn-close-policy-modal").addEventListener("click", function () {
    $("policy-modal").classList.add("hidden");
  });

  $("policy-form").addEventListener("submit", async function (e) {
    e.preventDefault();
    try {
      await api("/api/v1/admin/policies", {
        method: "POST",
        body: JSON.stringify({
          policy_id: $("pol-id").value.trim(),
          topic: $("pol-topic").value.trim() || "faq",
          title: $("pol-title").value.trim(),
          keywords: $("pol-keywords").value.trim(),
          content: $("pol-content").value.trim(),
          priority_tier: Number(($("pol-tier") && $("pol-tier").value) || 1),
          resolved_message_id: state.trainingSourceMessageId,
          resolved_question: state.trainingSourceQuestion,
        }),
      });
      state.trainingSourceMessageId = null;
      state.trainingSourceQuestion = null;
      $("policy-modal").classList.add("hidden");
      showToast("Đã lưu và đồng bộ tri thức mới vào PostgreSQL & CSV.");
      await loadTrainingData();
      await loadOverview();
      if (state.selectedSessionId && state.activeTab === "inbox") {
        await selectSession(state.selectedSessionId);
      }
    } catch (err) {
      showToast(err.message);
    }
  });

  $("slang-add-form").addEventListener("submit", async function (e) {
    e.preventDefault();
    const k = $("slang-key").value.trim().toLowerCase();
    const v = $("slang-val").value.trim();
    if (!k || !v) return;
    const nextMap = { ...(state.contextRules.slang_abbreviations || {}), [k]: v };
    $("slang-key").value = "";
    $("slang-val").value = "";
    await saveContextRules(nextMap);
  });

  $("btn-run-eval").addEventListener("click", async function () {
    const box = $("eval-result-box");
    box.classList.remove("hidden");
    box.innerHTML = "Đang chạy kiểm định bộ kịch bản ngữ cảnh...";
    try {
      const res = await api("/api/v1/admin/evaluate-ai", { method: "POST" });
      const failedItems = (res.details || []).filter((d) => !d.passed);
      box.innerHTML =
        "<strong>Kết quả kiểm định: " + res.score_percent + "% (" + res.passed + "/" + res.total + " kịch bản đạt chuẩn)</strong>" +
        (failedItems.length
          ? "<br/>Các kịch bản cần rà soát: " + failedItems.map((f) => escapeHtml(f.id)).join(", ")
          : "<br/>Toàn bộ kịch bản từ viết tắt, chân dung khách hàng, quy trình nhà máy và rào chắn y tế đều đạt chuẩn.");
    } catch (err) {
      box.textContent = "Lỗi kiểm định: " + err.message;
    }
  });

  $("btn-new-product").addEventListener("click", function () {
    openProductModal(null);
  });

  $("btn-close-product-modal").addEventListener("click", function () {
    $("product-modal").classList.add("hidden");
  });

  $("product-form").addEventListener("submit", async function (e) {
    e.preventDefault();
    try {
      await api("/api/v1/admin/products", {
        method: "POST",
        body: JSON.stringify({
          product_code: $("prod-code").value.trim(),
          category: $("prod-category").value.trim(),
          price_vnd: Number($("prod-price").value || 0),
          product_name: $("prod-name").value.trim(),
          unit: $("prod-unit").value.trim(),
          pack_spec: $("prod-pack").value.trim(),
          in_stock: $("prod-stock").checked,
          keywords: $("prod-keywords").value.trim(),
          ingredients: $("prod-ingredients").value.trim(),
          published_benefits: $("prod-benefits").value.trim(),
          usage_guide: $("prod-usage").value.trim(),
          storage_guide: $("prod-storage").value.trim(),
        }),
      });
      $("product-modal").classList.add("hidden");
      showToast("Đã cập nhật thông tin sản phẩm và đồng bộ dữ liệu.");
      await loadProducts();
      await loadOverview();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("btn-refresh-all").addEventListener("click", async function () {
    await refreshAll();
    showToast("Đã làm mới dữ liệu quản trị.");
  });

  async function refreshAll() {
    try {
      await Promise.all([loadOverview(), loadSessions()]);
      if (state.selectedSessionId && state.activeTab === "inbox") {
        const detail = await api("/api/v1/admin/sessions/" + encodeURIComponent(state.selectedSessionId));
        state.selectedSessionDetail = detail;
        renderSelectedConversation(detail);
      }
      if (state.activeTab === "training") await loadTrainingData();
      if (state.activeTab === "products") await loadProducts();
      if (state.activeTab === "orders") await loadOrdersAndSupport();
    } catch (err) {
      if ($("engine-pill-text")) $("engine-pill-text").textContent = "Đang chờ kết nối FastAPI...";
      showToast(err.message);
    }
  }

  let isAdminPolling = false;
  setInterval(async function () {
    if (isAdminPolling || document.visibilityState === "hidden") return;
    isAdminPolling = true;
    try {
      if (state.activeTab === "inbox") {
        await loadOverview();
        await loadSessions();
        if (state.selectedSessionId) {
          const detail = await api("/api/v1/admin/sessions/" + encodeURIComponent(state.selectedSessionId), { timeoutMs: 5000 });
          const oldCount = state.selectedSessionDetail ? (state.selectedSessionDetail.messages || []).length : -1;
          const newCount = (detail.messages || []).length;
          const oldTakeover = state.selectedSessionDetail ? state.selectedSessionDetail.session.human_takeover : null;
          if (newCount !== oldCount || detail.session.human_takeover !== oldTakeover) {
            state.selectedSessionDetail = detail;
            renderSelectedConversation(detail);
          }
        }
      } else if (state.activeTab === "training" && $("policy-modal").classList.contains("hidden")) {
        await loadOverview();
        await loadTrainingData();
      }
    } catch (_) {
    } finally {
      isAdminPolling = false;
    }
  }, 4500);

  refreshAll();
})();
