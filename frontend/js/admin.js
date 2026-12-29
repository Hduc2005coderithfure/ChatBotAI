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
    alerts: [],
    dataSync: null,
    promotions: [],
    promoFilter: "all",
    promoSelectedTargets: new Set(),
    contextRules: { slang_abbreviations: {}, customer_personas: [], synonym_groups: [] },
    trainingSourceMessageId: null,
    trainingSourceQuestion: null,
    policyModalImages: [],
    policyImagesModified: false,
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
    const stop = new Set([
      "cho", "minh", "toi", "ban", "hoi", "shop", "ben", "co", "khong", "ko", "la", "gi",
      "the", "nao", "anh", "chi", "em", "voi", "nhe", "nha", "a", "duoc", "dc", "sieu",
      "thi", "dt", "day", "vay", "ad", "oi", "muon", "can", "biet", "them", "ve", "tim",
      "hieu", "san", "pham", "nhung", "cac", "nay", "do", "kia", "giup", "tu", "van"
    ]);
    const words = String(question || "")
      .toLowerCase()
      .replace(/đ/g, "d")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9\s]/g, " ")
      .split(/\s+/)
      .filter((w) => w.length >= 2 && !stop.has(w));
    const phrases = [];
    if (words.length >= 2 && words.length <= 5) {
      phrases.push(words.join(" "));
    }
    for (let i = 0; i < words.length - 1; i++) {
      phrases.push(words[i] + " " + words[i + 1]);
    }
    const specialSingles = words.filter((w) => /\d/.test(w) || /^(vat|cod|iso|fda|hsd|nsx|halal|ocop)$/.test(w));
    const combined = phrases.length > 0
      ? [...new Set([...phrases.slice(0, 5), ...specialSingles])]
      : [...new Set(words.slice(0, 4))];
    return combined.join(", ");
  }

  function stateLabel(st) {
    const map = {
      EMPTY: { text: "Chưa nhắn gì", cls: "pill-gray" },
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
    if ($("badge-promotions")) $("badge-promotions").textContent = m.active_promotions_count || 0;

    const modeTxt =
      data.system.orchestrator_mode === "n8n_webhook"
        ? "Đang chạy qua n8n và Gemini"
        : "Đang chạy bộ não tại máy";
    const bm = data.brain_metrics || {};
    const hitSuffix = bm.total_turns > 0 ? " · Local " + bm.local_hit_rate_pct + "%" : "";
    if ($("engine-pill-text")) {
      $("engine-pill-text").textContent = modeTxt + hitSuffix;
    } else if ($("engine-pill")) {
      $("engine-pill").textContent = modeTxt + hitSuffix;
    }

    const supPill = $("pill-urgent-support");
    if (supPill) {
      const openSup = Number(m.open_support_count || 0);
      if ($("pill-urgent-support-count")) $("pill-urgent-support-count").textContent = openSup;
      supPill.classList.toggle("hidden", openSup <= 0);
      supPill.classList.toggle("is-danger", openSup > 0);
    }

    const alertPill = $("pill-ai-alerts");
    if (alertPill) {
      const alertCnt = Number(m.ai_alert_count || 0);
      if ($("pill-ai-alerts-count")) $("pill-ai-alerts-count").textContent = alertCnt;
      alertPill.classList.toggle("hidden", alertCnt <= 0);
      alertPill.classList.toggle("is-warn", alertCnt > 0);
    }

    const syncBadge = $("catalog-sync-badge");
    if (syncBadge) {
      const inSync = m.catalog_in_sync !== false;
      const diffCnt = Number(m.catalog_diff_count || 0);
      syncBadge.className = "pill " + (inSync ? "pill-green" : "pill-amber");
      syncBadge.textContent = inSync ? "Dữ liệu gốc: Khớp 0 lệch" : "Dữ liệu gốc: Lệch " + diffCnt + " mục";
    }

    const pendingBadge = $("orders-pending-sync-badge");
    if (pendingBadge) {
      const pCnt = Number(m.pending_sync_orders_count || 0);
      pendingBadge.className = "pill " + (pCnt > 0 ? "pill-red" : "pill-green");
      pendingBadge.textContent = pCnt > 0 ? pCnt + " đơn chờ đồng bộ Sheets" : "Đơn Sheets: Đã đồng bộ hết";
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
      msgs.forEach(function (m, idx) {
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
            const turnImgs = [];
            let initialReplyText = "";
            for (let j = idx + 1; j < msgs.length; j++) {
              const nextM = msgs[j];
              if (!nextM || nextM.role === "user") break;
              if (!initialReplyText && nextM.role === "assistant" && nextM.business_state === "CONSULTING" && nextM.content) {
                initialReplyText = String(nextM.content);
              }
              if (Array.isArray(nextM.images)) {
                nextM.images.forEach(function (im) {
                  if (im && im.url && im.category !== "customer_upload" && !turnImgs.includes(im.url)) {
                    turnImgs.push(im.url);
                  }
                });
              }
            }
            openPolicyModalFromQuestion(m.content, m.id || null, turnImgs, initialReplyText);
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
        "<strong>Trạng thái phiên:</strong> " + escapeHtml({ ACTIVE: "Đang mở", CLOSED: "Đã đóng" }[sess.status] || sess.status) + "<br/>" +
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
      const giftsAdminHtml = (draft.free_gifts || [])
        .map(function (g) {
          return "- [QUÀ TẶNG] " + escapeHtml(g.product_name) + " × " + (g.qty || 1) + " (0đ)";
        })
        .join("<br/>");
      const discAdminVnd = Number(draft.discount_vnd || 0);
      const discLineHtml = discAdminVnd > 0
        ? "Tạm tính gốc: " + formatVnd(draft.subtotal_vnd) + "<br/>" +
          "<span style='color:#047857;font-weight:600;'>Giảm giá" + (draft.voucher_code ? " (" + escapeHtml(draft.voucher_code) + ")" : "") + ": -" + formatVnd(discAdminVnd) + "</span><br/>"
        : "";
      blocks.push(
        '<div class="info-kv">' +
          "<strong>Đơn nháp: " + escapeHtml({ COLLECTING: "đang lấy thông tin", READY: "chờ khách xác nhận", READY_TO_CONFIRM: "chờ khách xác nhận", AWAITING_CONFIRMATION: "chờ khách xác nhận", CONFIRMED: "đã chốt", CANCELLED: "đã hủy" }[draft.status] || draft.status) + "</strong><br/>" +
          (draft.order_id ? "Mã đơn dự kiến: <code>" + escapeHtml(draft.order_id) + "</code><br/>" : "") +
          "Người nhận: " + escapeHtml(draft.customer_name || "Chưa có") + "<br/>" +
          "Điện thoại: " + escapeHtml(draft.customer_phone || "Chưa có") + "<br/>" +
          "Địa chỉ: " + escapeHtml(draft.shipping_address || "Chưa có") + "<br/>" +
          '<hr style="margin:7px 0;border:none;border-top:1px solid #d7e2db;"/>' +
          (itemsHtml || "Chưa có sản phẩm") + "<br/>" +
          (giftsAdminHtml ? giftsAdminHtml + "<br/>" : "") +
          discLineHtml +
          "<strong>" + (discAdminVnd > 0 ? "Thành tiền: " : "Tạm tính: ") + formatVnd(draft.total_vnd) + "</strong>" +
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
      const imgs = parsePipeImageUrls(p.image_urls);
      let thumbsHtml = "";
      if (imgs.length > 0) {
        const previewImgs = imgs
          .slice(0, 4)
          .map(function (u) {
            return '<img src="' + escapeHtml(u) + '" alt="" loading="lazy" />';
          })
          .join("");
        thumbsHtml =
          '<div class="pol-table-thumbs">' +
          previewImgs +
          '<span class="pill pill-green" style="font-size:0.68rem;">' +
          imgs.length +
          " ảnh</span></div>";
      }
      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td style='white-space:nowrap;'>" +
          '<select class="status-select tier-quick-select">' +
            '<option value="1"' + (tierStr === "1" ? " selected" : "") + ">Cấp 1 (Hàng đầu)</option>" +
            '<option value="2"' + (tierStr === "2" ? " selected" : "") + ">Cấp 2 (Ngữ cảnh)</option>" +
            '<option value="3"' + (tierStr === "3" ? " selected" : "") + ">Cấp 3 (Ít gặp)</option>" +
          "</select><br/>" +
          "<code style='font-size:0.71rem;color:#5f7066;'>" + escapeHtml(p.policy_id) + "</code>" +
          (hits > 0 ? ' <span class="pill pill-blue" style="font-size:0.67rem;">' + hits + " lượt</span>" : "") +
        "</td>" +
        "<td><strong>" + escapeHtml(p.title) + "</strong><br/><span class='muted-text' style='font-size:0.74rem;'>Từ khóa: " + escapeHtml(p.keywords) + "</span>" + thumbsHtml + "</td>" +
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
        "<span style='color:#00522b;font-weight:600;'>Nhóm sản phẩm:</span> " + escapeHtml(p.mapped_keywords || "");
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

  function parsePipeImageUrls(raw) {
    if (!raw) return [];
    const seen = [];
    String(raw)
      .split("|")
      .forEach(function (part) {
        const u = part.trim();
        if (u && !seen.includes(u)) seen.push(u);
      });
    return seen;
  }

  function addPolicyModalImage(url) {
    const clean = String(url || "").trim();
    if (!clean) return false;
    if (!state.policyModalImages.includes(clean)) {
      state.policyModalImages.push(clean);
      state.policyImagesModified = true;
      renderPolicyModalImages();
      return true;
    }
    return false;
  }

  function renderPolicyModalImages() {
    const grid = $("pol-image-preview-list");
    const countEl = $("pol-img-count");
    const clearBtn = $("btn-clear-pol-images");
    if (!grid) return;
    const imgs = state.policyModalImages || [];
    if (countEl) countEl.textContent = imgs.length + " ảnh";
    if (clearBtn) clearBtn.style.display = imgs.length > 0 ? "inline-flex" : "none";

    grid.innerHTML = "";
    if (!imgs.length) {
      grid.innerHTML = '<span class="pol-img-empty">Chưa có ảnh đính kèm (hệ thống sẽ tự gắn ảnh gốc/ảnh SP nếu bạn không bấm xóa).</span>';
      return;
    }
    imgs.forEach(function (url, index) {
      const card = document.createElement("div");
      card.className = "pol-img-card";
      card.innerHTML =
        '<a href="' +
        escapeHtml(url) +
        '" target="_blank" rel="noopener" title="Xem ảnh gốc">' +
        '<img src="' +
        escapeHtml(url) +
        '" alt="Ảnh tri thức" />' +
        "</a>" +
        '<button type="button" class="pol-img-remove" title="Gỡ ảnh này">×</button>';
      card.querySelector(".pol-img-remove").addEventListener("click", function () {
        state.policyModalImages.splice(index, 1);
        state.policyImagesModified = true;
        renderPolicyModalImages();
      });
      grid.appendChild(card);
    });
  }

  async function ensureProductsForPolicyPicker(autoSuggestQuestion) {
    if (!state.products || !state.products.length) {
      try {
        const data = await api("/api/v1/admin/products");
        state.products = data.products || [];
      } catch (_) {
        state.products = [];
      }
    }
    const sel = $("pol-prod-img-select");
    if (sel) {
      sel.innerHTML = '<option value="">-- Chọn ảnh từ sản phẩm có sẵn --</option>';
      state.products.forEach(function (p) {
        if (!p.image_url) return;
        const opt = document.createElement("option");
        opt.value = p.product_code;
        opt.textContent = "[" + p.product_code + "] " + p.product_name;
        sel.appendChild(opt);
      });
    }
    // Nếu đang bổ sung câu hỏi mới chưa có ảnh lượt chat mà câu hỏi gọi đích danh mã hoặc tên SP -> gợi sẵn ảnh SP đó
    if (autoSuggestQuestion && state.policyModalImages.length === 0 && state.products.length > 0) {
      const qLow = String(autoSuggestQuestion).toLowerCase();
      const matched = state.products.filter(function (p) {
        if (!p.image_url) return false;
        const codeLow = String(p.product_code || "").toLowerCase();
        const nameLow = String(p.product_name || "").toLowerCase();
        return (codeLow && qLow.includes(codeLow)) || (nameLow && qLow.includes(nameLow));
      });
      matched.slice(0, 3).forEach(function (p) {
        if (!state.policyModalImages.includes(p.image_url)) {
          state.policyModalImages.push(p.image_url);
        }
      });
      if (matched.length > 0) {
        renderPolicyModalImages();
      }
    }
  }

  function openPolicyModalFromQuestion(questionText, sourceMessageId, initialImages, initialContent) {
    state.trainingSourceMessageId = sourceMessageId || null;
    state.trainingSourceQuestion = questionText || null;
    state.policyImagesModified = false;
    $("policy-modal-title").textContent = "Bổ sung Tri thức từ Câu hỏi Khách hàng";
    $("policy-modal-hint").textContent = 'Câu hỏi gốc: "' + questionText + '" — Dữ liệu lưu sẽ đồng bộ ngay sang PostgreSQL và CSV.';
    const randSuffix = Math.floor(100 + Math.random() * 899);
    $("pol-id").value = "POL_FAQ_" + randSuffix;
    $("pol-id").readOnly = false;
    $("pol-topic").value = "customer_faq";
    if ($("pol-tier")) $("pol-tier").value = "1";
    $("pol-title").value = questionText.slice(0, 120);
    $("pol-keywords").value = extractSuggestedKeywords(questionText);
    $("pol-content").value = initialContent || "";
    if ($("pol-img-url-input")) $("pol-img-url-input").value = "";
    state.policyModalImages = Array.isArray(initialImages) ? initialImages.slice() : [];
    renderPolicyModalImages();
    ensureProductsForPolicyPicker(state.policyModalImages.length === 0 ? (questionText + " " + (initialContent || "")) : "");
    $("policy-modal").classList.remove("hidden");
    $("pol-content").focus();
  }

  function openPolicyModalForEdit(pol) {
    state.trainingSourceMessageId = null;
    state.trainingSourceQuestion = null;
    state.policyImagesModified = false;
    $("policy-modal-title").textContent = pol ? "Chỉnh sửa Chính sách / FAQ" : "Thêm Chính sách / FAQ mới";
    $("policy-modal-hint").textContent = "Nội dung cập nhật sẽ có hiệu lực ngay ở lượt tra cứu kế tiếp.";
    $("pol-id").value = pol ? pol.policy_id : "POL_FAQ_" + Math.floor(100 + Math.random() * 899);
    $("pol-id").readOnly = Boolean(pol);
    $("pol-topic").value = pol ? pol.topic : "faq";
    if ($("pol-tier")) $("pol-tier").value = pol ? String(pol.priority_tier || "2") : "1";
    $("pol-title").value = pol ? pol.title : "";
    $("pol-keywords").value = pol ? pol.keywords : "";
    $("pol-content").value = pol ? pol.content : "";
    if ($("pol-img-url-input")) $("pol-img-url-input").value = "";
    state.policyModalImages = pol ? parsePipeImageUrls(pol.image_urls) : [];
    renderPolicyModalImages();
    ensureProductsForPolicyPicker("");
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
    const [ordRes, supRes, alertRes, syncRes] = await Promise.all([
      api("/api/v1/admin/orders"),
      api("/api/v1/admin/support"),
      api("/api/v1/admin/alerts"),
      api("/api/v1/admin/data-sync"),
    ]);
    state.orders = ordRes.orders || [];
    state.supports = supRes.support_requests || [];
    state.alerts = alertRes.items || [];
    state.dataSync = syncRes || null;
    renderOrdersTable();
    renderSupportTable();
    renderAiAlertsTable();
    renderDataSyncSummary();
  }

  function renderDataSyncSummary() {
    if (!state.dataSync) return;
    const cat = state.dataSync.catalog || {};
    const syncBadge = $("catalog-sync-badge");
    if (syncBadge) {
      const inSync = cat.in_sync !== false;
      syncBadge.className = "pill " + (inSync ? "pill-green" : "pill-amber");
      syncBadge.textContent = inSync
        ? "Dữ liệu gốc (seed ↔ runtime): Khớp 0 lệch"
        : "Dữ liệu gốc: Lệch " + (cat.total_diffs || 0) + " mục";
    }
    const pendingBadge = $("orders-pending-sync-badge");
    if (pendingBadge) {
      const pCnt = Number(state.dataSync.pending_sync_orders_count || 0);
      pendingBadge.className = "pill " + (pCnt > 0 ? "pill-red" : "pill-green");
      pendingBadge.textContent = pCnt > 0 ? pCnt + " đơn chờ đồng bộ Sheets" : "Đơn Sheets: Đã đồng bộ hết";
    }
  }

  function renderAiAlertsTable() {
    const tb = $("ai-alerts-tbody");
    if (!tb) return;
    const badge = $("ai-alerts-total-badge");
    if (badge) {
      badge.className = "pill " + (state.alerts.length ? "pill-amber" : "pill-green");
      badge.textContent = state.alerts.length + " cảnh báo";
    }
    tb.innerHTML = "";
    if (!state.alerts.length) {
      tb.innerHTML = '<tr><td colspan="6" class="muted-text" style="text-align:center;padding:16px;">Chưa có cảnh báo AI bận hoặc lỗi kết nối nào.</td></tr>';
      return;
    }
    state.alerts.forEach(function (a) {
      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td>" + formatTime(a.at) + "</td>" +
        '<td><span class="pill pill-amber">' + escapeHtml(a.source || "ai") + "</span></td>" +
        "<td><code>" + escapeHtml(a.code || "") + "</code></td>" +
        "<td style='max-width:260px;font-size:0.78rem;'>" + escapeHtml(a.detail || "") + "</td>" +
        "<td><code>" + escapeHtml(a.session || "—") + "</code></td>" +
        "<td style='max-width:220px;font-size:0.78rem;'>" + escapeHtml(a.question || "") + "</td>";
      tb.appendChild(tr);
    });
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
      const syncSt = (o.sheet_sync_status || "SYNCED").toUpperCase();
      const syncCls = syncSt === "SYNCED" ? "pill-green" : "pill-red";
      const opts = statuses
        .map((st) => '<option value="' + st + '"' + (st === curr ? " selected" : "") + ">" + st + "</option>")
        .join("");
      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td><strong><code>" + escapeHtml(o.order_id) + "</code></strong><div style='margin-top:4px;'><span class='pill " + syncCls + "'>" + escapeHtml(syncSt) + "</span></div></td>" +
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
          '" target="_blank" rel="noopener" class="pill pill-green" style="text-decoration:none;display:inline-flex;align-items:center;gap:4px;">Xem ảnh đối chứng</a></div>'
        : "";
      const tr = document.createElement("tr");
      const isUrgentOpen = curr !== "RESOLVED" && String(s.support_id || "").toUpperCase().startsWith("SUP-");
      if (isUrgentOpen) {
        tr.classList.add("sup-row-urgent");
      }
      const urgentTag = isUrgentOpen ? '<div style="margin-top:4px;"><span class="pill pill-red">Khẩn · Chưa xử lý</span></div>' : "";
      tr.innerHTML =
        "<td><strong><code>" + escapeHtml(s.support_id) + "</code></strong>" + urgentTag + "</td>" +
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

  // ==================== TAB 5: KHUYẾN MÃI & CHÍNH SÁCH GIẢM GIÁ ====================
  async function loadPromotions() {
    const [promoRes, prodRes] = await Promise.all([
      api("/api/v1/admin/promotions"),
      state.products && state.products.length ? Promise.resolve({ products: state.products }) : api("/api/v1/admin/products"),
    ]);
    state.promotions = promoRes.promotions || [];
    if (prodRes && prodRes.products) {
      state.products = prodRes.products;
    }
    renderPromotionsTable();
  }

  function promoTypeLabel(t) {
    const map = {
      PRODUCT_DISCOUNT: "Giảm trực tiếp SP/Danh mục",
      BULK_QTY: "Combo Số lượng / Mua tặng",
      ORDER_THRESHOLD: "Giảm theo Mốc đơn hàng",
      VOUCHER: "Mã Voucher nhập chat",
    };
    return map[t] || t;
  }

  function promoStatusMeta(p) {
    const st = String(p.runtime_status || (p.is_active ? "ACTIVE" : "PAUSED")).toUpperCase();
    if (st === "ACTIVE") return { text: "Đang áp dụng", cls: "pill-green" };
    if (st === "SCHEDULED") return { text: "Chờ ngày mở", cls: "pill-blue" };
    if (st === "EXPIRED") return { text: "Đã hết hạn", cls: "pill-red" };
    return { text: "Đang tạm dừng", cls: "pill-gray" };
  }

  function renderPromotionsTable() {
    const tb = $("promotions-tbody");
    if (!tb) return;

    const liveCount = state.promotions.filter((p) => p.is_live).length;
    const liveVoucherCount = state.promotions.filter((p) => p.is_live && (p.promo_type === "VOUCHER" || p.voucher_code)).length;
    const inactiveCount = state.promotions.length - liveCount;

    if ($("promo-kpi-live")) $("promo-kpi-live").textContent = liveCount + " chương trình";
    if ($("promo-kpi-vouchers")) $("promo-kpi-vouchers").textContent = liveVoucherCount + " mã";
    if ($("promo-kpi-paused")) $("promo-kpi-paused").textContent = inactiveCount + " chương trình";
    if ($("badge-promotions")) $("badge-promotions").textContent = liveCount;

    const q = (($("promo-search") && $("promo-search").value) || "").trim().toLowerCase();
    const filtered = state.promotions.filter(function (p) {
      if (state.promoFilter === "live" && !p.is_live) return false;
      if (state.promoFilter === "product" && p.promo_type !== "PRODUCT_DISCOUNT" && p.promo_type !== "BULK_QTY") return false;
      if (state.promoFilter === "order" && p.promo_type !== "ORDER_THRESHOLD") return false;
      if (state.promoFilter === "voucher" && p.promo_type !== "VOUCHER" && !p.voucher_code) return false;
      if (state.promoFilter === "inactive" && p.is_live) return false;
      if (q) {
        const hay = [p.promo_id, p.title, p.public_summary, p.voucher_code, p.target_values, p.gift_product_code]
          .filter(Boolean)
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    tb.innerHTML = "";
    if (!filtered.length) {
      tb.innerHTML = '<tr><td colspan="6" class="muted-text" style="text-align:center;padding:20px;">Chưa có chính sách khuyến mãi nào khớp bộ lọc.</td></tr>';
      return;
    }

    filtered.forEach(function (p) {
      const stMeta = promoStatusMeta(p);
      let benefitLines = [];
      if (p.discount_kind === "PERCENT" && Number(p.discount_value) > 0) {
        let b = "Giảm <strong>" + Number(p.discount_value) + "%</strong>";
        if (Number(p.max_discount_vnd) > 0) b += " (tối đa " + formatVnd(p.max_discount_vnd) + ")";
        benefitLines.push(b);
      } else if (p.discount_kind === "FIXED_VND" && Number(p.discount_value) > 0) {
        benefitLines.push("Giảm <strong>" + formatVnd(p.discount_value) + "</strong>");
      }
      if (p.gift_product_code && Number(p.gift_qty) > 0) {
        const gProd = (state.products || []).find((x) => x.product_code === p.gift_product_code);
        const gLabel = gProd ? gProd.product_name : p.gift_product_code;
        benefitLines.push("Tặng <strong>" + Number(p.gift_qty) + " × " + escapeHtml(gLabel) + "</strong>");
      }
      if (p.voucher_code) {
        benefitLines.push('Mã nhập: <code>' + escapeHtml(p.voucher_code) + "</code>");
      }

      let scopeHtml = "";
      if (p.scope_type === "ALL") {
        scopeHtml = "<span>Toàn cửa hàng (44 SP)</span>";
      } else {
        const vals = String(p.target_values || "").split("|").filter(Boolean);
        const preview = vals.slice(0, 5).map((v) => "<code>" + escapeHtml(v) + "</code>").join(" ");
        const more = vals.length > 5 ? ' <span class="muted-text">+' + (vals.length - 5) + " mã</span>" : "";
        scopeHtml =
          "<div>" + (p.scope_type === "CATEGORY" ? "Danh mục:" : "Sản phẩm (" + vals.length + " mã):") + "</div>" +
          '<div class="promo-target-chips">' + preview + more + "</div>";
      }
      const condBits = [];
      if (Number(p.min_qty) > 1) condBits.push("SL từ " + Number(p.min_qty) + " SP");
      if (Number(p.min_subtotal_vnd) > 0) condBits.push("Đơn từ " + formatVnd(p.min_subtotal_vnd));
      const condHtml = condBits.length
        ? '<div class="muted-text" style="font-size:0.74rem;margin-top:3px;">Điều kiện: ' + escapeHtml(condBits.join(" · ")) + "</div>"
        : "";

      const dateHtml =
        p.start_date || p.end_date
          ? escapeHtml((p.start_date || "Ngay") + " → " + (p.end_date || "Không giới hạn"))
          : '<span class="muted-text">Luôn mở</span>';

      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td style='white-space:nowrap;'>" +
          '<span class="pill ' + stMeta.cls + '">' + escapeHtml(stMeta.text) + "</span><br/>" +
          '<button type="button" class="btn btn-sm ' + (p.is_active ? "btn-outline" : "btn-primary") + ' btn-toggle-promo" style="margin-top:6px;">' +
            (p.is_active ? "Tạm dừng" : "Bật ngay") +
          "</button>" +
          (p.stackable ? '<div style="margin-top:5px;"><span class="pill pill-blue" style="font-size:0.67rem;">Cho cộng dồn</span></div>' : "") +
        "</td>" +
        "<td>" +
          "<strong>" + escapeHtml(p.title) + "</strong><br/>" +
          "<code style='font-size:0.71rem;color:#5f7066;'>" + escapeHtml(p.promo_id) + "</code><br/>" +
          "<span class='muted-text' style='font-size:0.76rem;'>Chatbot báo: " + escapeHtml(p.public_summary) + "</span>" +
        "</td>" +
        "<td>" +
          '<span class="pill pill-amber" style="margin-bottom:4px;display:inline-block;">' + escapeHtml(promoTypeLabel(p.promo_type)) + "</span><br/>" +
          benefitLines.join("<br/>") +
        "</td>" +
        "<td>" + scopeHtml + condHtml + "</td>" +
        "<td style='white-space:nowrap;font-size:0.77rem;'>" + dateHtml + "</td>" +
        "<td style='white-space:nowrap;'>" +
          '<button type="button" class="btn btn-ghost btn-sm btn-edit-promo">Sửa</button> ' +
          '<button type="button" class="btn btn-danger btn-sm btn-del-promo">Xóa</button>' +
        "</td>";

      tr.querySelector(".btn-toggle-promo").addEventListener("click", async function () {
        try {
          await api("/api/v1/admin/promotions/" + encodeURIComponent(p.promo_id) + "/toggle", {
            method: "PATCH",
            body: JSON.stringify({ is_active: !p.is_active }),
          });
          showToast((!p.is_active ? "Đã kích hoạt " : "Đã tạm dừng ") + p.promo_id + ".");
          await loadPromotions();
          await loadOverview();
        } catch (err) {
          showToast(err.message);
        }
      });

      tr.querySelector(".btn-edit-promo").addEventListener("click", function () {
        openPromoModal(p);
      });

      tr.querySelector(".btn-del-promo").addEventListener("click", async function () {
        if (!confirm("Xác nhận xóa chính sách khuyến mãi [" + p.promo_id + "]?")) return;
        try {
          await api("/api/v1/admin/promotions/" + encodeURIComponent(p.promo_id), { method: "DELETE" });
          showToast("Đã xóa chính sách " + p.promo_id + ".");
          await loadPromotions();
          await loadOverview();
        } catch (err) {
          showToast(err.message);
        }
      });

      tb.appendChild(tr);
    });
  }

  function populatePromoGiftSelect(selectedCode) {
    const sel = $("promo-gift-code");
    if (!sel) return;
    sel.innerHTML = '<option value="">-- Không tặng kèm sản phẩm --</option>';
    (state.products || []).forEach(function (prod) {
      const inStock = String(prod.in_stock || "").toUpperCase() === "TRUE";
      const opt = document.createElement("option");
      opt.value = prod.product_code;
      opt.textContent =
        "[" + prod.product_code + "] " + prod.product_name + " (" + formatVnd(prod.price_vnd) + (inStock ? "" : " - Tạm hết") + ")";
      if (selectedCode && prod.product_code === selectedCode) opt.selected = true;
      sel.appendChild(opt);
    });
  }

  function renderPromoTargetChecklist() {
    const scope = $("promo-scope-type") ? $("promo-scope-type").value : "ALL";
    const box = $("promo-target-box");
    const listEl = $("promo-target-checklist");
    const countEl = $("promo-target-count");
    if (!box || !listEl) return;

    if (scope === "ALL") {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    const q = (($("promo-target-search") && $("promo-target-search").value) || "").trim().toLowerCase();
    listEl.innerHTML = "";

    let entries = [];
    if (scope === "CATEGORY") {
      const cats = Array.from(new Set((state.products || []).map((p) => String(p.category || "").trim()).filter(Boolean)));
      entries = cats.map((c) => ({ value: c, label: c }));
    } else {
      entries = (state.products || []).map((p) => ({
        value: p.product_code,
        label: "[" + p.product_code + "] " + p.product_name + " (" + formatVnd(p.price_vnd) + ")",
      }));
    }

    const visibleEntries = entries.filter((e) => !q || e.label.toLowerCase().includes(q) || e.value.toLowerCase().includes(q));
    visibleEntries.forEach(function (entry) {
      const lbl = document.createElement("label");
      lbl.className = "promo-check-item";
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.value = entry.value;
      chk.checked = state.promoSelectedTargets.has(entry.value);
      chk.addEventListener("change", function () {
        if (chk.checked) state.promoSelectedTargets.add(entry.value);
        else state.promoSelectedTargets.delete(entry.value);
        if (countEl) countEl.textContent = state.promoSelectedTargets.size + " mục đã chọn";
      });
      const span = document.createElement("span");
      span.textContent = entry.label;
      lbl.appendChild(chk);
      lbl.appendChild(span);
      listEl.appendChild(lbl);
    });
    if (countEl) countEl.textContent = state.promoSelectedTargets.size + " mục đã chọn";
  }

  function buildAutoPromoSummaryText() {
    const pType = $("promo-type").value;
    const dKind = $("promo-discount-kind").value;
    const dVal = Number($("promo-discount-value").value || 0);
    const maxCap = Number($("promo-max-discount").value || 0);
    const minQty = Number($("promo-min-qty").value || 1);
    const minSub = Number($("promo-min-subtotal").value || 0);
    const vCode = ($("promo-voucher-code").value || "").trim().toUpperCase();
    const gCode = $("promo-gift-code").value;
    const gQty = Number($("promo-gift-qty").value || 0);
    const scope = $("promo-scope-type").value;

    const parts = [];
    if (pType === "VOUCHER" && vCode) {
      parts.push("Nhập mã " + vCode);
    } else if (minQty > 1) {
      parts.push("Mua từ " + minQty + " sản phẩm");
    } else if (minSub > 0) {
      parts.push("Đơn hàng từ " + formatVnd(minSub));
    } else {
      parts.push("Ưu đãi");
    }

    if (scope === "CATEGORY" && state.promoSelectedTargets.size > 0) {
      parts.push("nhóm " + Array.from(state.promoSelectedTargets).join(", "));
    } else if (scope === "PRODUCTS" && state.promoSelectedTargets.size > 0 && state.promoSelectedTargets.size <= 3) {
      const names = Array.from(state.promoSelectedTargets).map((c) => {
        const pr = (state.products || []).find((x) => x.product_code === c);
        return pr ? pr.product_name : c;
      });
      parts.push("cho " + names.join(", "));
    }

    if (dKind === "PERCENT" && dVal > 0) {
      parts.push("giảm " + dVal + "%" + (maxCap > 0 ? " (tối đa " + formatVnd(maxCap) + ")" : ""));
    } else if (dKind === "FIXED_VND" && dVal > 0) {
      parts.push("giảm ngay " + formatVnd(dVal));
    }

    if (gCode && gQty > 0) {
      const gp = (state.products || []).find((x) => x.product_code === gCode);
      parts.push("tặng kèm " + gQty + " " + (gp ? gp.product_name : gCode));
    }

    if (pType === "VOUCHER" && minSub > 0) {
      parts.push("cho đơn từ " + formatVnd(minSub));
    }
    return parts.join(" ");
  }

  async function openPromoModal(p) {
    if (!state.products || !state.products.length) {
      try {
        const prodRes = await api("/api/v1/admin/products");
        state.products = prodRes.products || [];
      } catch (_) {}
    }
    $("promo-modal-title").textContent = p
      ? "Chỉnh sửa Chính sách [" + p.promo_id + "]"
      : "Thêm Chính sách Giảm giá / Khuyến mãi mới";
    $("promo-id").value = p ? p.promo_id : "KM_UUDAI_" + Math.floor(100 + Math.random() * 899);
    $("promo-id").readOnly = Boolean(p);
    $("promo-type").value = p ? p.promo_type : "PRODUCT_DISCOUNT";
    $("promo-voucher-code").value = p ? p.voucher_code || "" : "";
    $("promo-title").value = p ? p.title : "";
    $("promo-discount-kind").value = p ? p.discount_kind : "PERCENT";
    $("promo-discount-value").value = p ? Number(p.discount_value || 0) : 5;
    $("promo-max-discount").value = p ? Number(p.max_discount_vnd || 0) : 0;
    $("promo-min-qty").value = p ? Number(p.min_qty || 1) : 1;
    $("promo-min-subtotal").value = p ? Number(p.min_subtotal_vnd || 0) : 0;
    populatePromoGiftSelect(p ? p.gift_product_code : "");
    $("promo-gift-qty").value = p && p.gift_product_code ? Number(p.gift_qty || 1) : 0;
    $("promo-scope-type").value = p ? p.scope_type : "ALL";
    state.promoSelectedTargets = new Set(
      p && p.target_values ? String(p.target_values).split("|").map((x) => x.trim()).filter(Boolean) : []
    );
    if ($("promo-target-search")) $("promo-target-search").value = "";
    renderPromoTargetChecklist();
    $("promo-start-date").value = p ? p.start_date || "" : "";
    $("promo-end-date").value = p ? p.end_date || "" : "";
    $("promo-is-active").checked = p ? Boolean(p.is_active) : true;
    $("promo-stackable").checked = p ? Boolean(p.stackable) : false;
    $("promo-public-summary").value = p ? p.public_summary || "" : "";
    $("promo-modal").classList.remove("hidden");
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
    if (tabName === "promotions") loadPromotions();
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

  if ($("btn-clear-pol-images")) {
    $("btn-clear-pol-images").addEventListener("click", function () {
      state.policyModalImages = [];
      state.policyImagesModified = true;
      renderPolicyModalImages();
    });
  }

  if ($("btn-upload-pol-img") && $("pol-img-file")) {
    $("btn-upload-pol-img").addEventListener("click", function () {
      $("pol-img-file").value = "";
      $("pol-img-file").click();
    });

    $("pol-img-file").addEventListener("change", async function (e) {
      const files = Array.from(e.target.files || []);
      if (!files.length) return;
      const uploadBtn = $("btn-upload-pol-img");
      const origTxt = uploadBtn.textContent;
      uploadBtn.disabled = true;
      uploadBtn.textContent = "Đang tải ảnh...";
      try {
        for (const file of files) {
          const dataUrl = await new Promise(function (resolve, reject) {
            const reader = new FileReader();
            reader.onload = function () {
              resolve(String(reader.result || ""));
            };
            reader.onerror = function () {
              reject(new Error("Không đọc được tệp ảnh."));
            };
            reader.readAsDataURL(file);
          });
          const uploaded = await api("/api/v1/admin/policies/upload-image", {
            method: "POST",
            body: JSON.stringify({
              image_data_url: dataUrl,
              image_name: file.name,
            }),
          });
          if (uploaded && uploaded.url) {
            addPolicyModalImage(uploaded.url);
          }
        }
        showToast("Đã tải và gắn ảnh vào mục tri thức.");
      } catch (err) {
        showToast(err.message);
      } finally {
        uploadBtn.disabled = false;
        uploadBtn.textContent = origTxt;
      }
    });
  }

  if ($("btn-add-prod-img")) {
    $("btn-add-prod-img").addEventListener("click", function () {
      const sel = $("pol-prod-img-select");
      const code = sel ? sel.value : "";
      if (!code) {
        showToast("Vui lòng chọn một sản phẩm trong danh sách trước khi gắn ảnh.");
        return;
      }
      const prod = (state.products || []).find(function (x) {
        return x.product_code === code;
      });
      if (prod && prod.image_url) {
        const added = addPolicyModalImage(prod.image_url);
        showToast(added ? "Đã gắn ảnh sản phẩm " + prod.product_name + "." : "Ảnh sản phẩm này đã có trong danh sách.");
      }
    });
  }

  if ($("btn-add-pol-url")) {
    $("btn-add-pol-url").addEventListener("click", function () {
      const inp = $("pol-img-url-input");
      const raw = inp ? inp.value.trim() : "";
      if (!raw) return;
      if (!raw.startsWith("/") && !raw.startsWith("https://") && !raw.startsWith("http://")) {
        showToast("Đường dẫn ảnh cần bắt đầu bằng /static/..., /uploads/... hoặc https://...");
        return;
      }
      addPolicyModalImage(raw);
      inp.value = "";
    });
  }

  $("policy-form").addEventListener("submit", async function (e) {
    e.preventDefault();
    try {
      const imgs = state.policyModalImages || [];
      const payloadBody = {
        policy_id: $("pol-id").value.trim(),
        topic: $("pol-topic").value.trim() || "faq",
        title: $("pol-title").value.trim(),
        keywords: $("pol-keywords").value.trim(),
        content: $("pol-content").value.trim(),
        priority_tier: Number(($("pol-tier") && $("pol-tier").value) || 1),
        resolved_message_id: state.trainingSourceMessageId,
        resolved_question: state.trainingSourceQuestion,
      };
      if (imgs.length > 0) {
        payloadBody.image_urls = imgs.join("|");
        payloadBody.clear_images = false;
      } else if (state.policyImagesModified) {
        payloadBody.image_urls = "";
        payloadBody.clear_images = true;
      }
      await api("/api/v1/admin/policies", {
        method: "POST",
        body: JSON.stringify(payloadBody),
      });
      state.policyImagesModified = false;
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

  if ($("promo-filters")) {
    $("promo-filters").addEventListener("click", function (e) {
      const pill = e.target.closest(".filter-pill");
      if (!pill) return;
      state.promoFilter = pill.dataset.pfilter || "all";
      document.querySelectorAll("#promo-filters .filter-pill").forEach((p) => p.classList.toggle("active", p === pill));
      renderPromotionsTable();
    });
  }

  if ($("promo-search")) {
    $("promo-search").addEventListener("input", renderPromotionsTable);
  }

  if ($("btn-new-promo")) {
    $("btn-new-promo").addEventListener("click", function () {
      openPromoModal(null);
    });
  }

  if ($("btn-close-promo-modal")) {
    $("btn-close-promo-modal").addEventListener("click", function () {
      $("promo-modal").classList.add("hidden");
    });
  }

  if ($("promo-scope-type")) {
    $("promo-scope-type").addEventListener("change", function () {
      state.promoSelectedTargets = new Set();
      renderPromoTargetChecklist();
    });
  }

  if ($("promo-target-search")) {
    $("promo-target-search").addEventListener("input", renderPromoTargetChecklist);
  }

  if ($("btn-promo-select-visible")) {
    $("btn-promo-select-visible").addEventListener("click", function () {
      document.querySelectorAll("#promo-target-checklist input[type='checkbox']").forEach(function (chk) {
        chk.checked = true;
        state.promoSelectedTargets.add(chk.value);
      });
      if ($("promo-target-count")) $("promo-target-count").textContent = state.promoSelectedTargets.size + " mục đã chọn";
    });
  }

  if ($("btn-promo-clear-targets")) {
    $("btn-promo-clear-targets").addEventListener("click", function () {
      state.promoSelectedTargets = new Set();
      renderPromoTargetChecklist();
    });
  }

  if ($("promo-gift-code")) {
    $("promo-gift-code").addEventListener("change", function () {
      if ($("promo-gift-code").value && Number($("promo-gift-qty").value || 0) === 0) {
        $("promo-gift-qty").value = 1;
      } else if (!$("promo-gift-code").value) {
        $("promo-gift-qty").value = 0;
      }
    });
  }

  if ($("btn-auto-promo-summary")) {
    $("btn-auto-promo-summary").addEventListener("click", function () {
      $("promo-public-summary").value = buildAutoPromoSummaryText();
    });
  }

  if ($("promo-form")) {
    $("promo-form").addEventListener("submit", async function (e) {
      e.preventDefault();
      try {
        const scopeVal = $("promo-scope-type").value;
        const targetsArr = scopeVal === "ALL" ? [] : Array.from(state.promoSelectedTargets);
        if (scopeVal !== "ALL" && targetsArr.length === 0) {
          showToast("Vui lòng tích chọn ít nhất 1 danh mục hoặc sản phẩm áp dụng.");
          return;
        }
        const giftCode = $("promo-gift-code").value.trim();
        const giftQty = giftCode ? Math.max(1, Number($("promo-gift-qty").value || 1)) : 0;
        const summaryVal = $("promo-public-summary").value.trim() || buildAutoPromoSummaryText();
        await api("/api/v1/admin/promotions", {
          method: "POST",
          body: JSON.stringify({
            promo_id: $("promo-id").value.trim().toUpperCase(),
            title: $("promo-title").value.trim(),
            promo_type: $("promo-type").value,
            discount_kind: $("promo-discount-kind").value,
            discount_value: Number($("promo-discount-value").value || 0),
            max_discount_vnd: Number($("promo-max-discount").value || 0),
            scope_type: scopeVal,
            target_values: targetsArr.join("|"),
            min_qty: Math.max(1, Number($("promo-min-qty").value || 1)),
            min_subtotal_vnd: Math.max(0, Number($("promo-min-subtotal").value || 0)),
            voucher_code: ($("promo-voucher-code").value || "").trim().toUpperCase(),
            gift_product_code: giftCode,
            gift_qty: giftQty,
            stackable: $("promo-stackable").checked,
            is_active: $("promo-is-active").checked,
            start_date: $("promo-start-date").value || "",
            end_date: $("promo-end-date").value || "",
            public_summary: summaryVal,
          }),
        });
        $("promo-modal").classList.add("hidden");
        showToast("Đã lưu chính sách khuyến mãi và đồng bộ sang CSV + PostgreSQL.");
        await loadPromotions();
        await loadOverview();
      } catch (err) {
        showToast(err.message);
      }
    });
  }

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

  if ($("pill-urgent-support")) {
    $("pill-urgent-support").addEventListener("click", async function () {
      switchTab("orders");
      await loadOrdersAndSupport();
      const supTbl = $("support-tbody");
      if (supTbl) supTbl.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  }

  if ($("pill-ai-alerts")) {
    $("pill-ai-alerts").addEventListener("click", async function () {
      switchTab("orders");
      await loadOrdersAndSupport();
      const panel = $("ai-alerts-panel");
      if (panel) panel.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }

  if ($("btn-retry-sync-orders")) {
    $("btn-retry-sync-orders").addEventListener("click", async function () {
      try {
        const res = await api("/api/v1/admin/orders/retry-sync", { method: "POST", timeoutMs: 25000 });
        if (res.attempted === 0) {
          showToast("Không có đơn hàng nào đang chờ đồng bộ Google Sheets.");
        } else if (res.synced > 0) {
          showToast("Đã đồng bộ thành công " + res.synced + "/" + res.attempted + " đơn lên Google Sheets.");
        } else {
          showToast("Chưa đồng bộ được (" + (res.reason || "lỗi kết nối") + "), đã giữ trạng thái chờ thử lại.");
        }
        await Promise.all([loadOrdersAndSupport(), loadOverview()]);
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  if ($("btn-reconcile-data-sync")) {
    $("btn-reconcile-data-sync").addEventListener("click", async function () {
      try {
        const res = await api("/api/v1/admin/data-sync/reconcile", { method: "POST", timeoutMs: 15000 });
        const diffs = (res.catalog && res.catalog.total_diffs) || 0;
        showToast(
          diffs === 0
            ? "Đã đồng bộ nguồn dữ liệu gốc (seed → runtime): 0 dòng lệch."
            : "Đã chạy đồng bộ, còn " + diffs + " mục lệch cần kiểm tra."
        );
        await Promise.all([loadOrdersAndSupport(), loadOverview()]);
      } catch (err) {
        showToast(err.message);
      }
    });
  }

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
      if (state.activeTab === "promotions") await loadPromotions();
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
