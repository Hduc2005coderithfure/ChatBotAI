(function () {
  "use strict";

  const els = {
    statusDot: document.getElementById("status-dot"),
    connectionLabel: document.getElementById("connection-label"),
    sessionBadge: document.getElementById("session-badge"),
    modeIndicatorBadge: document.getElementById("mode-indicator-badge"),
    takeoverBanner: document.getElementById("takeover-banner"),
    btnNewSession: document.getElementById("btn-new-session"),
    btnHandoff: document.getElementById("btn-handoff"),
    errorBanner: document.getElementById("error-banner"),
    errorText: document.getElementById("error-text"),
    btnCloseError: document.getElementById("btn-close-error"),
    quickPrompts: document.getElementById("quick-prompts"),
    smartSuggestions: document.getElementById("smart-suggestions"),
    chatMessages: document.getElementById("chat-messages"),
    typingIndicator: document.getElementById("typing-indicator"),
    typingLabel: document.getElementById("typing-label"),
    draftCard: document.getElementById("draft-order-card"),
    draftVersion: document.getElementById("draft-version"),
    draftStatusBadge: document.getElementById("draft-status-badge"),
    draftBody: document.getElementById("draft-body"),
    btnConfirmOrder: document.getElementById("btn-confirm-order"),
    chatForm: document.getElementById("chat-form"),
    imageFileInput: document.getElementById("image-file-input"),
    btnAttachImage: document.getElementById("btn-attach-image"),
    composerImagePreview: document.getElementById("composer-image-preview"),
    attachmentThumb: document.getElementById("attachment-thumb"),
    attachmentName: document.getElementById("attachment-name"),
    btnRemoveImage: document.getElementById("btn-remove-image"),
    messageInput: document.getElementById("message-input"),
    charCounter: document.getElementById("char-counter"),
    btnSend: document.getElementById("btn-send"),
    handoffModal: document.getElementById("handoff-modal"),
    handoffForm: document.getElementById("handoff-form"),
    handoffPhone: document.getElementById("handoff-phone"),
    handoffReason: document.getElementById("handoff-reason"),
    btnCancelHandoff: document.getElementById("btn-cancel-handoff"),
    btnSubmitHandoff: document.getElementById("btn-submit-handoff"),
    lightbox: document.getElementById("image-lightbox"),
    lightboxImg: document.getElementById("lightbox-img"),
    lightboxTitle: document.getElementById("lightbox-title"),
    lightboxCaption: document.getElementById("lightbox-caption"),
    lightboxCounter: document.getElementById("lightbox-counter"),
    btnCloseLightbox: document.getElementById("btn-close-lightbox"),
    btnPrevImg: document.getElementById("btn-prev-img"),
    btnNextImg: document.getElementById("btn-next-img"),
  };

  let state = {
    sessionId: null,
    isBusy: false,
    humanTakeover: false,
    currentDraft: null,
    renderedMessageCount: 0,
    lastRenderedSignature: "",
    lightboxItems: [],
    lightboxIndex: 0,
    pendingImage: null,
  };

  function generateClientMsgId() {
    if (window.crypto && window.crypto.randomUUID) {
      return window.crypto.randomUUID();
    }
    return "msg-" + Date.now() + "-" + Math.random().toString(16).slice(2, 10);
  }

  function formatVnd(amount) {
    if (typeof amount !== "number") return "Cần xác nhận";
    return amount.toLocaleString("vi-VN") + "đ";
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showError(message) {
    els.errorText.textContent = message;
    els.errorBanner.classList.remove("hidden");
  }

  function hideError() {
    els.errorBanner.classList.add("hidden");
    els.errorText.textContent = "";
  }

  function updateTakeoverUI(isTakeover) {
    state.humanTakeover = Boolean(isTakeover);
    if (els.takeoverBanner) {
      els.takeoverBanner.classList.toggle("hidden", !state.humanTakeover);
    }
    if (els.modeIndicatorBadge) {
      els.modeIndicatorBadge.classList.toggle("is-human", state.humanTakeover);
      els.modeIndicatorBadge.innerHTML = state.humanTakeover
        ? '<span class="mode-dot"></span><span>Chuyên viên đang hỗ trợ</span>'
        : '<span class="mode-dot"></span><span>Trợ lý trực tuyến</span>';
    }
  }

  function setBusy(busy, labelText) {
    state.isBusy = busy;
    els.btnSend.disabled = busy;
    els.btnNewSession.disabled = busy;
    els.btnConfirmOrder.disabled = busy;
    if (els.btnAttachImage) {
      els.btnAttachImage.disabled = busy;
    }
    if (els.typingLabel) {
      els.typingLabel.textContent = labelText || "Đang soạn phản hồi";
    }
    if (busy) {
      els.typingIndicator.classList.remove("hidden");
    } else {
      els.typingIndicator.classList.add("hidden");
    }
    scrollToBottom();
  }

  function clearPendingImage() {
    state.pendingImage = null;
    if (els.imageFileInput) {
      els.imageFileInput.value = "";
    }
    if (els.composerImagePreview) {
      els.composerImagePreview.classList.add("hidden");
    }
    if (els.attachmentThumb) {
      els.attachmentThumb.src = "";
    }
  }

  function prepareImageFile(file) {
    return new Promise(function (resolve, reject) {
      if (!file) {
        reject(new Error("Chưa chọn tệp hình ảnh."));
        return;
      }
      const allowedTypes = ["image/jpeg", "image/jpg", "image/png", "image/webp"];
      const lowerName = (file.name || "").toLowerCase();
      const validExt = /\.(jpe?g|png|webp)$/.test(lowerName);
      if (allowedTypes.indexOf(file.type) === -1 && !validExt) {
        reject(new Error("Anh/chị vui lòng chọn ảnh định dạng JPG, PNG hoặc WEBP nhé ạ."));
        return;
      }
      if (file.size > 12 * 1024 * 1024) {
        reject(new Error("Ảnh vượt quá 12MB. Anh/chị vui lòng chọn ảnh nhỏ hơn ạ."));
        return;
      }

      const reader = new FileReader();
      reader.onerror = function () {
        reject(new Error("Không thể đọc tệp hình ảnh vừa chọn."));
      };
      reader.onload = function () {
        const rawDataUrl = String(reader.result || "");
        const img = new Image();
        img.onerror = function () {
          reject(new Error("Tệp hình ảnh bị lỗi hoặc không hợp lệ."));
        };
        img.onload = function () {
          const maxDim = 1600;
          const w = img.naturalWidth || img.width;
          const h = img.naturalHeight || img.height;
          if (w <= maxDim && h <= maxDim && file.size <= 1400 * 1024) {
            resolve({ dataUrl: rawDataUrl, name: file.name || "anh-san-pham.jpg" });
            return;
          }
          const scale = Math.min(maxDim / w, maxDim / h, 1);
          const targetW = Math.max(1, Math.round(w * scale));
          const targetH = Math.max(1, Math.round(h * scale));
          const canvas = document.createElement("canvas");
          canvas.width = targetW;
          canvas.height = targetH;
          const ctx2d = canvas.getContext("2d");
          ctx2d.drawImage(img, 0, 0, targetW, targetH);
          const compressedUrl = canvas.toDataURL("image/jpeg", 0.88);
          resolve({ dataUrl: compressedUrl, name: file.name || "anh-san-pham.jpg" });
        };
        img.src = rawDataUrl;
      };
      reader.readAsDataURL(file);
    });
  }

  async function handleSelectImageFile(file) {
    if (!file) return;
    hideError();
    try {
      const prepared = await prepareImageFile(file);
      state.pendingImage = prepared;
      if (els.attachmentThumb) els.attachmentThumb.src = prepared.dataUrl;
      if (els.attachmentName) els.attachmentName.textContent = prepared.name;
      if (els.composerImagePreview) els.composerImagePreview.classList.remove("hidden");
      els.messageInput.focus();
    } catch (err) {
      clearPendingImage();
      showError(err.message || "Không thể đính kèm ảnh.");
    }
  }

  function scrollToBottom() {
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
  }

  function openLightbox(items, startIndex) {
    if (!Array.isArray(items) || items.length === 0) return;
    state.lightboxItems = items;
    state.lightboxIndex = startIndex || 0;
    updateLightboxSlide();
    els.lightbox.classList.remove("hidden");
  }

  function updateLightboxSlide() {
    const total = state.lightboxItems.length;
    if (!total) return;
    const item = state.lightboxItems[state.lightboxIndex];
    els.lightboxImg.src = item.url;
    els.lightboxImg.alt = item.title || "Hình ảnh Siêu thị DT";
    els.lightboxTitle.textContent = item.title || "";
    els.lightboxCaption.textContent = item.caption || "";
    els.lightboxCounter.textContent = total > 1 ? state.lightboxIndex + 1 + " / " + total : "";
    els.btnPrevImg.classList.toggle("hidden", total <= 1);
    els.btnNextImg.classList.toggle("hidden", total <= 1);
  }

  function closeLightbox() {
    els.lightbox.classList.add("hidden");
    els.lightboxImg.src = "";
  }

  const WELCOME_QUICK_REPLIES = [
    { label: "Tìm hiểu Yến chưng đường phèn", message: "Tôi muốn tìm hiểu sản phẩm yến chưng đường phèn" },
    { label: "Yến ít ngọt cho ông bà, người lớn tuổi", message: "Ông bà kiêng ngọt, cho mình xem dòng ít ngọt cho người lớn tuổi" },
    { label: "Yến dinh dưỡng và Sữa yến cho bé", message: "Tôi muốn tìm hiểu sản phẩm yến chưng cho bé" },
    { label: "Rong nho tách nước Okinawa", message: "Tôi muốn tìm hiểu sản phẩm rong nho tách nước" },
    { label: "Tư vấn Hộp quà biếu sức khỏe", message: "Mình muốn mua làm hộp quà đi biếu tặng lịch sự" },
  ];

  function handleQuickReplyClick(item) {
    if (!item) return;
    if (item.action === "open_image_picker") {
      if (els.imageFileInput) {
        els.imageFileInput.click();
      }
      return;
    }
    if (item.prefill) {
      els.messageInput.value = item.prefill;
      els.charCounter.textContent = item.prefill.length + "/1000";
      els.messageInput.focus();
      const commaIdx = item.prefill.indexOf(",");
      if (commaIdx > 0 && els.messageInput.setSelectionRange) {
        els.messageInput.setSelectionRange(commaIdx, commaIdx);
      }
      return;
    }
    const msgToSend = item.message || item.send || "";
    if (msgToSend) {
      sendChatMessage(msgToSend);
    }
  }

  function clearOldInlineQuickReplies() {
    if (!els.chatMessages) return;
    els.chatMessages.querySelectorAll(".msg-quick-replies").forEach(function (el) {
      el.remove();
    });
  }

  function renderSmartSuggestions(replyText, businessState, images, quickReplies) {
    if (!els.smartSuggestions) return;
    els.smartSuggestions.innerHTML = "";

    // Khi dải nút phản hồi nhanh đã gắn trực tiếp dưới tin nhắn mới nhất thì ẩn thanh lặp phía dưới để giao diện gọn gàng
    const hasInline = Boolean(els.chatMessages && els.chatMessages.querySelector(".msg-quick-replies"));
    if (state.humanTakeover || hasInline) {
      els.smartSuggestions.classList.add("hidden");
      return;
    }

    const suggestions = Array.isArray(quickReplies) && quickReplies.length > 0 ? quickReplies.slice() : [];
    if (!suggestions.length) {
      els.smartSuggestions.classList.add("hidden");
      return;
    }

    suggestions.forEach(function (item) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "smart-chip";
      btn.textContent = item.label;
      btn.addEventListener("click", function () {
        handleQuickReplyClick(item);
      });
      els.smartSuggestions.appendChild(btn);
    });
    els.smartSuggestions.classList.remove("hidden");
  }

  function appendMessageBubble(role, content, meta = {}) {
    if (role === "user") {
      clearOldInlineQuickReplies();
    }
    const row = document.createElement("div");
    let cssRole = "assistant";
    if (role === "user") cssRole = "user";
    else if (role === "staff") cssRole = "staff";
    else if (role === "system_notice") cssRole = "system_notice";
    row.className = "msg-row " + cssRole;

    if (role === "staff") {
      const senderLabel = document.createElement("div");
      senderLabel.className = "msg-sender-label";
      senderLabel.textContent = "Chuyên viên tư vấn Siêu thị DT";
      row.appendChild(senderLabel);
    }

    const bubble = document.createElement("div");
    bubble.className = "msg-bubble";
    bubble.textContent = content;
    row.appendChild(bubble);

    if (role === "system_notice") {
      els.chatMessages.appendChild(row);
      scrollToBottom();
      return;
    }

    if (Array.isArray(meta.images) && meta.images.length > 0) {
      const gallery = document.createElement("div");
      gallery.className = "msg-gallery";
      meta.images.forEach(function (imgItem, idx) {
        const card = document.createElement("div");
        card.className = "gallery-card";
        card.title = "Bấm để xem ảnh lớn";

        const imgEl = document.createElement("img");
        imgEl.src = imgItem.url;
        imgEl.alt = imgItem.title || "Hình ảnh Siêu thị DT";
        imgEl.loading = "lazy";
        imgEl.onload = scrollToBottom;
        card.appendChild(imgEl);

        const info = document.createElement("div");
        info.className = "gallery-info";
        const titleEl = document.createElement("div");
        titleEl.className = "gallery-title";
        titleEl.textContent = imgItem.title || "";
        info.appendChild(titleEl);

        if (imgItem.caption) {
          const capEl = document.createElement("div");
          capEl.className = "gallery-caption";
          capEl.textContent = imgItem.caption;
          info.appendChild(capEl);
        }
        card.appendChild(info);

        card.addEventListener("click", function () {
          openLightbox(meta.images, idx);
        });
        gallery.appendChild(card);
      });
      row.appendChild(gallery);
    }

    if (role === "assistant" && !state.humanTakeover && Array.isArray(meta.quickReplies) && meta.quickReplies.length > 0) {
      clearOldInlineQuickReplies();
      const qrBox = document.createElement("div");
      qrBox.className = "msg-quick-replies";
      const hint = document.createElement("div");
      hint.className = "msg-qr-hint";
      hint.textContent = "Gợi ý chọn nhanh:";
      qrBox.appendChild(hint);

      const listEl = document.createElement("div");
      listEl.className = "msg-qr-list";
      meta.quickReplies.forEach(function (opt) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "msg-qr-btn";
        b.textContent = opt.label;
        b.addEventListener("click", function () {
          handleQuickReplyClick(opt);
        });
        listEl.appendChild(b);
      });
      qrBox.appendChild(listEl);
      row.appendChild(qrBox);
    }

    const metaRow = document.createElement("div");
    metaRow.className = "msg-meta";
    const timeSpan = document.createElement("span");
    const dateObj = meta.createdAt ? new Date(meta.createdAt) : new Date();
    timeSpan.textContent = isNaN(dateObj.getTime())
      ? ""
      : dateObj.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
    metaRow.appendChild(timeSpan);

    if (meta.referenceId) {
      const refSpan = document.createElement("span");
      refSpan.className = "ref-tag";
      refSpan.textContent = "Mã: " + meta.referenceId;
      metaRow.appendChild(refSpan);
    }

    if (meta.handoff && meta.handoff.requested) {
      const hSpan = document.createElement("span");
      hSpan.className = "ref-tag";
      hSpan.textContent = meta.handoff.staff_notified
        ? "Đã chuyển bộ phận hỗ trợ"
        : meta.handoff.saved_to_queue
        ? "Đã lưu hàng đợi hỗ trợ"
        : "Đã tiếp nhận yêu cầu";
      metaRow.appendChild(hSpan);
    }

    row.appendChild(metaRow);
    els.chatMessages.appendChild(row);
    scrollToBottom();
  }

  function renderWelcomeIfEmpty() {
    if (els.chatMessages.children.length === 0) {
      appendMessageBubble(
        "assistant",
        "Dạ Siêu thị DT chào anh/chị ạ. Bên em chuyên yến chưng sẵn, hộp quà yến và rong nho chính hãng Nhà máy D&T Khánh Hòa. Anh/chị đang tìm sản phẩm dùng cho gia đình, cho bé hay làm quà biếu để em tư vấn nhanh ạ?",
        { quickReplies: WELCOME_QUICK_REPLIES }
      );
      renderSmartSuggestions("", "CONSULTING", [], WELCOME_QUICK_REPLIES);
    }
  }

  function computeHistorySignature(messages) {
    if (!Array.isArray(messages) || !messages.length) return "0";
    const last = messages[messages.length - 1];
    const imgCount = Array.isArray(last.images) ? last.images.length : 0;
    return messages.length + ":" + (last.id || "") + ":" + (last.role || "") + ":" + imgCount;
  }

  function renderFullHistory(messages) {
    els.chatMessages.innerHTML = "";
    if (Array.isArray(messages) && messages.length > 0) {
      messages.forEach(function (m) {
        appendMessageBubble(m.role, m.content, {
          createdAt: m.created_at,
          referenceId: m.reference_id,
          images: m.images || [],
          quickReplies: m.quick_replies || [],
        });
      });
      const lastBot = messages
        .slice()
        .reverse()
        .find(function (x) {
          return x.role === "assistant";
        });
      if (lastBot) {
        renderSmartSuggestions(lastBot.content, lastBot.business_state, lastBot.images || [], lastBot.quick_replies || []);
      }
    } else {
      renderWelcomeIfEmpty();
    }
    state.renderedMessageCount = Array.isArray(messages) ? messages.length : 0;
    state.lastRenderedSignature = computeHistorySignature(messages);
  }

  function renderDraftOrder(draft, businessState) {
    state.currentDraft = draft || null;
    if (!draft || draft.status === "CONFIRMED" || draft.status === "CANCELLED") {
      els.draftCard.classList.add("hidden");
      els.draftCard.classList.remove("price-warning");
      return;
    }

    els.draftCard.classList.remove("hidden");
    if (businessState === "PRICE_CHANGED") {
      els.draftCard.classList.add("price-warning");
    } else {
      els.draftCard.classList.remove("price-warning");
    }
    els.draftVersion.textContent = "v" + (draft.version || 1);

    const statusLabels = {
      COLLECTING: draft.awaiting_profile_confirmation
        ? "Chờ xác nhận thông tin nhận hàng"
        : "Đang bổ sung thông tin",
      READY_TO_CONFIRM:
        businessState === "PRICE_CHANGED" ? "Giá vừa cập nhật – Cần xác nhận lại" : "Đủ thông tin – Chờ xác nhận",
      CONFIRMING: "Đang xử lý xác nhận",
      PENDING_VERIFY: "Đang đối chiếu mã đơn",
    };
    els.draftStatusBadge.textContent = statusLabels[draft.status] || draft.status;

    const custGridHtml =
      '<div class="draft-customer-grid">' +
        "<div><span class='draft-field-label'>Người nhận</span><span class='draft-field-val'>" + escapeHtml(draft.customer_name || "Chưa bổ sung") + "</span></div>" +
        "<div><span class='draft-field-label'>Số điện thoại</span><span class='draft-field-val'>" + escapeHtml(draft.customer_phone || "Chưa bổ sung") + "</span></div>" +
        "<div><span class='draft-field-label'>Địa chỉ giao hàng</span><span class='draft-field-val'>" + escapeHtml(draft.shipping_address || "Chưa bổ sung") + "</span></div>" +
      "</div>";

    const itemsHtml = (Array.isArray(draft.items) ? draft.items : [])
      .map(function (item) {
        const thumb = item.image_url
          ? '<img class="draft-item-thumb" src="' + escapeHtml(item.image_url) + '" alt="' + escapeHtml(item.product_name) + '" />'
          : "";
        return (
          '<div class="draft-item-row">' +
            '<div class="draft-item-left">' +
              thumb +
              '<span class="draft-item-name">' + escapeHtml(item.product_name) + " × " + Number(item.qty || 1) + "</span>" +
            "</div>" +
            '<span class="draft-item-price">' + formatVnd(item.line_total_vnd) + "</span>" +
          "</div>"
        );
      })
      .join("");

    const giftsHtml = (Array.isArray(draft.free_gifts) ? draft.free_gifts : [])
      .map(function (gift) {
        return (
          '<div class="draft-item-row draft-gift-row">' +
            '<div class="draft-item-left">' +
              '<span class="draft-gift-badge">Quà tặng</span>' +
              '<span class="draft-item-name">' + escapeHtml(gift.product_name) + " × " + Number(gift.qty || 1) + "</span>" +
            "</div>" +
            '<span class="draft-item-price">0đ</span>' +
          "</div>"
        );
      })
      .join("");

    const discountVnd = Number(draft.discount_vnd || 0);
    const subtotalVnd = Number(draft.subtotal_vnd || 0);
    const totalVnd = Number(draft.total_vnd !== undefined && draft.total_vnd !== null ? draft.total_vnd : subtotalVnd);
    let promoHtml = "";
    if (discountVnd > 0 || draft.promotion_summary) {
      const voucherTag = draft.voucher_code ? " (Mã: " + escapeHtml(draft.voucher_code) + ")" : "";
      promoHtml =
        '<div class="draft-promo-box">' +
          '<div class="draft-promo-row">' +
            "<span>Tạm tính gốc:</span>" +
            "<span>" + formatVnd(subtotalVnd) + "</span>" +
          "</div>" +
          (discountVnd > 0
            ? '<div class="draft-promo-row">' +
                "<span>Ưu đãi giảm giá" + voucherTag + ":</span>" +
                "<strong>-" + formatVnd(discountVnd) + "</strong>" +
              "</div>"
            : '<div class="draft-promo-row">' +
                "<span>Ưu đãi áp dụng:</span>" +
                "<strong>" + escapeHtml(draft.promotion_summary) + "</strong>" +
              "</div>") +
        "</div>";
    }

    const upsellHtml = draft.upsell_hint
      ? '<div class="draft-upsell-hint">' + escapeHtml(draft.upsell_hint) + "</div>"
      : "";

    const shipTxt =
      draft.shipping_fee_vnd !== null && draft.shipping_fee_vnd !== undefined
        ? formatVnd(draft.shipping_fee_vnd)
        : draft.shipping_fee_note || "Nhân viên xác nhận theo địa chỉ thực tế";

    const summaryHtml =
      '<div class="draft-summary-bar">' +
        "<span>Phí giao hàng: " + escapeHtml(shipTxt) + "</span>" +
        "<strong>" + (discountVnd > 0 ? "Thành tiền: " : "Tạm tính: ") + formatVnd(totalVnd) + "</strong>" +
      "</div>";

    els.draftBody.innerHTML = custGridHtml + itemsHtml + giftsHtml + promoHtml + upsellHtml + summaryHtml;

    if (
      !draft.awaiting_profile_confirmation &&
      (draft.status === "READY_TO_CONFIRM" || draft.status === "PENDING_VERIFY")
    ) {
      els.btnConfirmOrder.classList.remove("hidden");
      els.btnConfirmOrder.textContent =
        draft.status === "PENDING_VERIFY" ? "Kiểm tra lại trạng thái đơn" : "Xác nhận đặt hàng";
    } else {
      els.btnConfirmOrder.classList.add("hidden");
    }
  }

  async function apiFetch(url, options = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 25000);
    try {
      const resp = await fetch(url, {
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          ...(options.headers || {}),
        },
        ...options,
        signal: controller.signal,
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const msg = data.message || "Có lỗi xảy ra (HTTP " + resp.status + ").";
        const err = new Error(msg);
        err.status = resp.status;
        err.errorCode = data.error_code;
        throw err;
      }
      return data;
    } catch (err) {
      if (err.name === "AbortError") {
        throw new Error("Yêu cầu quá thời gian chờ 25 giây. Anh/chị vui lòng thử lại ạ.");
      }
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }

  async function initOrResetSession(reset = false) {
    hideError();
    try {
      const data = await apiFetch("/api/v1/sessions", {
        method: "POST",
        body: JSON.stringify({ reset: Boolean(reset) }),
      });
      state.sessionId = data.session_id;
      els.statusDot.className = "status-dot online";
      els.connectionLabel.textContent = "Trực tuyến";
      els.sessionBadge.textContent = "Phiên: " + data.session_id.slice(0, 8);
      updateTakeoverUI(data.human_takeover);
      renderFullHistory(data.messages || []);
      renderDraftOrder(data.draft_order);
    } catch (err) {
      els.statusDot.className = "status-dot offline";
      els.connectionLabel.textContent = "Mất kết nối";
      showError("Không thể khởi tạo phiên làm việc: " + err.message);
    }
  }

  let isLivePolling = false;
  async function pollLiveSessionUpdates() {
    if (isLivePolling || !state.sessionId || state.isBusy || document.visibilityState === "hidden") return;
    isLivePolling = true;
    const ctrl = new AbortController();
    const tId = setTimeout(function () { ctrl.abort(); }, 4000);
    try {
      const resp = await fetch("/api/v1/sessions/current", {
        method: "GET",
        credentials: "same-origin",
        signal: ctrl.signal,
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (Boolean(data.human_takeover) !== state.humanTakeover) {
        updateTakeoverUI(data.human_takeover);
      }
      const sig = computeHistorySignature(data.messages || []);
      if (sig !== state.lastRenderedSignature) {
        renderFullHistory(data.messages || []);
        renderDraftOrder(data.draft_order);
      }
    } catch (_) {
    } finally {
      clearTimeout(tId);
      isLivePolling = false;
    }
  }

  async function sendChatMessage(rawText) {
    const text = (rawText || "").trim();
    const attachedImage = state.pendingImage;
    if (!text && !attachedImage) {
      showError("Anh/chị vui lòng nhập tin nhắn hoặc đính kèm ảnh sản phẩm trước khi gửi ạ.");
      return;
    }
    if (text.length > 1000) {
      showError("Tin nhắn vượt quá giới hạn 1000 ký tự.");
      return;
    }
    if (state.isBusy) return;

    hideError();
    const clientMsgId = generateClientMsgId();
    const displayUserText = text || "[Đã gửi ảnh kiểm tra]";
    const localUserImages = attachedImage
      ? [{ url: attachedImage.dataUrl, title: attachedImage.name || "Ảnh sản phẩm", caption: "Ảnh bạn đã đính kèm" }]
      : [];
    appendMessageBubble("user", displayUserText, { images: localUserImages });
    els.messageInput.value = "";
    els.charCounter.textContent = "0/1000";
    clearPendingImage();
    setBusy(true, attachedImage ? "Đang nhận diện hình ảnh & hạn sử dụng" : "Đang soạn phản hồi");

    try {
      const reqPayload = {
        message: text,
        client_msg_id: clientMsgId,
      };
      if (attachedImage) {
        reqPayload.image_data_url = attachedImage.dataUrl;
        reqPayload.image_name = attachedImage.name;
      }
      const res = await apiFetch("/api/v1/chat/messages", {
        method: "POST",
        body: JSON.stringify(reqPayload),
      });
      updateTakeoverUI(res.human_takeover);
      if (res.business_state !== "HUMAN_TAKEOVER_WAITING") {
        appendMessageBubble("assistant", res.reply, {
          referenceId: res.reference_id,
          handoff: res.handoff,
          images: res.images || [],
          quickReplies: res.quick_replies || [],
        });
        renderSmartSuggestions(res.reply, res.business_state, res.images || [], res.quick_replies || []);
      } else if (els.smartSuggestions) {
        els.smartSuggestions.classList.add("hidden");
      }
      renderDraftOrder(res.draft_order, res.business_state);
      await pollLiveSessionUpdates();
    } catch (err) {
      showError(err.message);
      if (err.status === 401) {
        await initOrResetSession(true);
      }
    } finally {
      setBusy(false);
      els.messageInput.focus();
    }
  }

  async function handleConfirmOrder() {
    if (!state.currentDraft || state.isBusy) return;
    hideError();
    setBusy(true);
    try {
      const res = await apiFetch("/api/v1/orders/confirm", {
        method: "POST",
        body: JSON.stringify({
          draft_id: state.currentDraft.draft_id,
          version: state.currentDraft.version,
        }),
      });
      appendMessageBubble("assistant", res.reply, {
        referenceId: res.reference_id,
        handoff: res.handoff,
        images: res.images || [],
        quickReplies: res.quick_replies || [],
      });
      renderDraftOrder(res.draft_order, res.business_state);
      renderSmartSuggestions(res.reply, res.business_state, res.images || [], res.quick_replies || []);
      await pollLiveSessionUpdates();
    } catch (err) {
      showError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleHandoffSubmit(evt) {
    evt.preventDefault();
    const reason = els.handoffReason.value.trim();
    const phone = els.handoffPhone.value.trim();
    if (reason.length < 2) {
      showError("Vui lòng nhập nội dung cần nhân viên hỗ trợ.");
      return;
    }
    els.handoffModal.classList.add("hidden");
    hideError();
    appendMessageBubble("user", "[Yêu cầu gặp nhân viên] " + reason);
    setBusy(true);

    try {
      const res = await apiFetch("/api/v1/support/handoff", {
        method: "POST",
        body: JSON.stringify({
          reason: reason,
          contact_phone: phone || null,
        }),
      });
      appendMessageBubble("assistant", res.reply, {
        referenceId: res.reference_id,
        handoff: res.handoff,
        images: res.images || [],
      });
      els.handoffForm.reset();
      await pollLiveSessionUpdates();
    } catch (err) {
      showError(err.message);
    } finally {
      setBusy(false);
    }
  }

  if (els.btnAttachImage && els.imageFileInput) {
    els.btnAttachImage.addEventListener("click", function () {
      els.imageFileInput.click();
    });
    els.imageFileInput.addEventListener("change", function (e) {
      const file = e.target.files && e.target.files[0];
      if (file) {
        handleSelectImageFile(file);
      }
    });
  }

  if (els.btnRemoveImage) {
    els.btnRemoveImage.addEventListener("click", clearPendingImage);
  }

  els.messageInput.addEventListener("paste", function (e) {
    const items = (e.clipboardData && e.clipboardData.items) || [];
    for (let i = 0; i < items.length; i++) {
      if (items[i].type && items[i].type.indexOf("image/") === 0) {
        const blob = items[i].getAsFile();
        if (blob) {
          e.preventDefault();
          handleSelectImageFile(blob);
          return;
        }
      }
    }
  });

  els.chatForm.addEventListener("submit", function (e) {
    e.preventDefault();
    sendChatMessage(els.messageInput.value);
  });

  els.messageInput.addEventListener("input", function () {
    els.charCounter.textContent = els.messageInput.value.length + "/1000";
  });

  els.messageInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChatMessage(els.messageInput.value);
    }
  });

  els.btnNewSession.addEventListener("click", function () {
    initOrResetSession(true);
  });

  els.btnCloseError.addEventListener("click", hideError);

  els.quickPrompts.addEventListener("click", function (e) {
    const chip = e.target.closest(".chip");
    if (chip && chip.dataset.prompt) {
      sendChatMessage(chip.dataset.prompt);
    }
  });

  els.btnConfirmOrder.addEventListener("click", handleConfirmOrder);

  els.btnHandoff.addEventListener("click", function () {
    els.handoffModal.classList.remove("hidden");
    els.handoffReason.focus();
  });

  els.btnCancelHandoff.addEventListener("click", function () {
    els.handoffModal.classList.add("hidden");
  });

  els.handoffForm.addEventListener("submit", handleHandoffSubmit);

  els.btnCloseLightbox.addEventListener("click", closeLightbox);
  els.lightbox.addEventListener("click", function (e) {
    if (e.target === els.lightbox) closeLightbox();
  });
  els.btnPrevImg.addEventListener("click", function () {
    if (!state.lightboxItems.length) return;
    state.lightboxIndex = (state.lightboxIndex - 1 + state.lightboxItems.length) % state.lightboxItems.length;
    updateLightboxSlide();
  });
  els.btnNextImg.addEventListener("click", function () {
    if (!state.lightboxItems.length) return;
    state.lightboxIndex = (state.lightboxIndex + 1) % state.lightboxItems.length;
    updateLightboxSlide();
  });
  document.addEventListener("keydown", function (e) {
    if (els.lightbox.classList.contains("hidden")) return;
    if (e.key === "Escape") closeLightbox();
    if (e.key === "ArrowLeft") els.btnPrevImg.click();
    if (e.key === "ArrowRight") els.btnNextImg.click();
  });

  initOrResetSession(false);
  setInterval(pollLiveSessionUpdates, 3500);
})();
