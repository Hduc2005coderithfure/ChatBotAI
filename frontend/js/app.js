(function () {
  "use strict";

  const els = {
    statusDot: document.getElementById("status-dot"),
    connectionLabel: document.getElementById("connection-label"),
    shelf: document.getElementById("shelf"),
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
    draftStatusBadge: document.getElementById("draft-status-badge"),
    draftBody: document.getElementById("draft-body"),
    btnToggleDraft: document.getElementById("btn-toggle-draft"),
    btnDiscardDraft: document.getElementById("btn-discard-draft"),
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
    els.connectionLabel.textContent = state.humanTakeover ? "Nhân viên đang trả lời" : "Trả lời ngay";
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
      els.typingLabel.textContent = labelText || "Em đang trả lời";
    }
    if (busy) {
      els.typingIndicator.classList.remove("hidden");
    } else {
      els.typingIndicator.classList.add("hidden");
    }
    scrollToBottom();
  }

  // Ô nhập tự cao theo nội dung; bộ đếm chỉ hiện khi sắp hết chỗ
  function syncComposer() {
    const len = els.messageInput.value.length;
    els.messageInput.style.height = "auto";
    els.messageInput.style.height = Math.min(els.messageInput.scrollHeight, 140) + "px";
    els.charCounter.textContent = len + "/1000";
    els.charCounter.classList.toggle("hidden", len < 800);
  }

  const imageLoadQueue = [];
  const loadedImageUrls = new Set();
  let activeImageLoads = 0;

  function pumpImageQueue() {
    if (activeImageLoads >= 1 || imageLoadQueue.length === 0) return;
    const job = imageLoadQueue.shift();
    if (!job || !job.imgEl) {
      pumpImageQueue();
      return;
    }
    if (loadedImageUrls.has(job.url)) {
      job.imgEl.onload = job.onLoad || null;
      job.imgEl.src = job.url;
      pumpImageQueue();
      return;
    }
    activeImageLoads += 1;
    let settled = false;
    function finish(ok) {
      if (settled) return;
      settled = true;
      activeImageLoads = Math.max(0, activeImageLoads - 1);
      if (ok) {
        loadedImageUrls.add(job.url);
        if (job.onLoad) job.onLoad();
        setTimeout(pumpImageQueue, 30);
      } else if (job.tries < 2) {
        job.tries += 1;
        setTimeout(function () {
          imageLoadQueue.push(job);
          pumpImageQueue();
        }, 350 * job.tries);
        setTimeout(pumpImageQueue, 60);
      } else {
        if (job.onFail) job.onFail();
        setTimeout(pumpImageQueue, 30);
      }
    }
    job.imgEl.onload = function () { finish(true); };
    job.imgEl.onerror = function () { finish(false); };
    const sep = job.url.indexOf("?") >= 0 ? "&" : "?";
    job.imgEl.src = job.tries > 0 ? job.url + sep + "_r=" + job.tries : job.url;
  }

  function enqueueImageLoad(imgEl, url, opts) {
    if (!imgEl || !url) return;
    const cfg = opts || {};
    if (loadedImageUrls.has(url)) {
      imgEl.onload = cfg.onLoad || null;
      imgEl.src = url;
      return;
    }
    const job = {
      imgEl: imgEl,
      url: url,
      tries: 0,
      onLoad: cfg.onLoad || null,
      onFail: cfg.onFail || null,
    };
    if (cfg.priority) {
      imageLoadQueue.unshift(job);
    } else {
      imageLoadQueue.push(job);
    }
    pumpImageQueue();
  }

  async function loadShelf() {
    if (!els.shelf) return;
    try {
      const data = await apiFetch("/api/v1/shelf");
      (data.items || []).forEach(function (item) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "shelf-item tone-" + item.tone;
        const img = document.createElement("img");
        img.alt = "";
        enqueueImageLoad(img, item.image_url, {
          onFail: function () { img.remove(); },
        });
        const text = document.createElement("span");
        text.className = "shelf-text";
        const name = document.createElement("span");
        name.className = "shelf-name";
        name.textContent = item.name;
        const price = document.createElement("span");
        price.className = "shelf-price";
        price.textContent = "từ " + formatVnd(item.price_from_vnd);
        text.append(name, price);
        btn.append(img, text);
        btn.addEventListener("click", function () { sendChatMessage(item.prompt); });
        els.shelf.appendChild(btn);
      });
    } catch (_) {
      // Không có kệ hàng thì khách vẫn chat bình thường
    }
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

  // Nút gợi ý trên web chỉ để chữ, bỏ biểu tượng ở đầu nhãn
  function plainLabel(label) {
    return String(label || "").replace(/^[^\p{L}\p{N}]+/u, "");
  }

  function scrollToBottom() {
    const box = els.chatMessages;
    const last = box.lastElementChild;
    box.scrollTop = box.scrollHeight;
    // Câu trả lời cao hơn khung nhìn thì đưa đầu câu lên trên, khách khỏi phải kéo ngược
    if (last && last.classList.contains("assistant")) {
      const gap = last.getBoundingClientRect().top - box.getBoundingClientRect().top;
      if (gap < 0) box.scrollTop += gap - 12;
    }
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
    { label: "Yến uống hằng ngày", message: "Yến đường phèn có mấy loại?" },
    { label: "Cho ông bà kiêng ngọt", message: "Ông bà kiêng ngọt, cho mình xem dòng ít ngọt cho người lớn tuổi" },
    { label: "Cho bé", message: "Cho mình xem yến cho bé" },
    { label: "Rong nho", message: "Cho mình xem rong nho" },
    { label: "Quà biếu", message: "Cho mình xem hộp quà yến" },
  ];

  const WELCOME_TEXT =
    "Siêu thị DT chào anh/chị ạ. Em là trợ lý AI, hỗ trợ anh/chị 24/7. Anh/chị tìm món cho gia đình, cho bé hay làm quà biếu ạ?";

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
      syncComposer();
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
      btn.textContent = plainLabel(item.label);
      btn.addEventListener("click", function () {
        handleQuickReplyClick(item);
      });
      els.smartSuggestions.appendChild(btn);
    });
    els.smartSuggestions.classList.remove("hidden");
  }

  // Dòng bắt đầu bằng "- " hiện thành mục danh sách cho dễ đọc; luôn dùng textContent nên không chèn được HTML
  function fillBubble(bubble, content, role) {
    const text = String(content || "");
    if (role !== "assistant" && role !== "staff") {
      bubble.textContent = text;
      return;
    }
    text.split("\n").forEach(function (line) {
      if (!line.trim()) return;
      const el = document.createElement("span");
      const isItem = /^\s*[-•]\s+/.test(line);
      el.className = isItem ? "msg-line is-item" : "msg-line";
      el.textContent = isItem ? line.replace(/^\s*[-•]\s+/, "") : line;
      bubble.appendChild(el);
    });
  }

  function appendMessageBubble(role, content, meta = {}) {
    if (role === "user") {
      document.body.classList.add("in-chat");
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
      senderLabel.textContent = "Nhân viên Siêu thị DT";
      row.appendChild(senderLabel);
    }

    const bubble = document.createElement("div");
    bubble.className = "msg-bubble";
    fillBubble(bubble, content, role);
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
        const card = document.createElement("button");
        card.type = "button";
        card.className = "gallery-card";
        card.title = "Bấm để xem ảnh lớn";

        const imgEl = document.createElement("img");
        imgEl.alt = imgItem.title || "Hình ảnh Siêu thị DT";
        enqueueImageLoad(imgEl, imgItem.url, { onLoad: scrollToBottom, priority: true });
        card.appendChild(imgEl);

        const info = document.createElement("span");
        info.className = "gallery-info";
        const titleEl = document.createElement("span");
        titleEl.className = "gallery-title";
        titleEl.textContent = imgItem.title || "";
        info.appendChild(titleEl);

        if (imgItem.caption) {
          const capEl = document.createElement("span");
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
      const listEl = document.createElement("div");
      listEl.className = "msg-qr-list";
      meta.quickReplies.forEach(function (opt) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "msg-qr-btn";
        b.textContent = plainLabel(opt.label);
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
        ? "Đã báo nhân viên"
        : "Đã ghi nhận yêu cầu";
      metaRow.appendChild(hSpan);
    }

    row.appendChild(metaRow);
    els.chatMessages.appendChild(row);
    scrollToBottom();
  }

  function renderWelcomeIfEmpty() {
    if (els.chatMessages.children.length === 0) {
      appendMessageBubble("assistant", WELCOME_TEXT, { quickReplies: WELCOME_QUICK_REPLIES });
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
    document.body.classList.remove("in-chat");
    if (Array.isArray(messages) && messages.length > 0) {
      // Câu chào chỉ có trên trang, không nằm trong lịch sử: vẽ lại để không biến mất sau tin đầu của khách
      if (messages[0].role === "user") {
        appendMessageBubble("assistant", WELCOME_TEXT, { createdAt: messages[0].created_at });
      }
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

  function draftField(label, value) {
    return (
      "<div><span class='draft-field-label'>" + label + "</span><span class='draft-field-val" + (value ? "'>" + escapeHtml(value) : " is-empty'>Chưa có") + "</span></div>"
    );
  }

  function setDraftCollapsed(collapsed) {
    state.draftCollapsed = Boolean(collapsed);
    els.draftCard.classList.toggle("collapsed", state.draftCollapsed);
    if (els.btnToggleDraft) {
      els.btnToggleDraft.textContent = state.draftCollapsed ? "▴" : "▾";
      els.btnToggleDraft.title = state.draftCollapsed ? "Mở xem đơn" : "Thu gọn đơn";
      els.btnToggleDraft.setAttribute("aria-expanded", state.draftCollapsed ? "false" : "true");
    }
    if (state.currentDraft && els.draftStatusBadge) {
      const itemsCount = (state.currentDraft.items || []).reduce(function (acc, it) {
        return acc + Number(it.qty || 1);
      }, 0);
      const tot = Number(
        state.currentDraft.total_vnd !== undefined && state.currentDraft.total_vnd !== null
          ? state.currentDraft.total_vnd
          : state.currentDraft.subtotal_vnd || 0
      );
      if (state.draftCollapsed) {
        els.draftStatusBadge.textContent = itemsCount + " món · " + formatVnd(tot);
      } else if (state.draftStatusText) {
        els.draftStatusBadge.textContent = state.draftStatusText;
      }
    }
  }

  async function discardDraftOrder(productCode) {
    if (state.isBusy || !state.currentDraft) return;
    if (!productCode && !window.confirm("Anh/chị muốn bỏ đơn nháp hiện tại không?")) {
      return;
    }
    hideError();
    setBusy(true, productCode ? "Đang gỡ món khỏi đơn" : "Đang bỏ đơn nháp");
    try {
      const qs = productCode ? "?product_code=" + encodeURIComponent(productCode) : "";
      const res = await apiFetch("/api/v1/orders/draft" + qs, { method: "DELETE" });
      if (res.reply) {
        appendMessageBubble("assistant", res.reply, {
          images: res.images || [],
          quickReplies: res.quick_replies || [],
        });
      }
      renderDraftOrder(res.draft_order || null, res.business_state);
      renderSmartSuggestions(res.reply || "", res.business_state || "CONSULTING", res.images || [], res.quick_replies || []);
    } catch (err) {
      showError(err.message || "Chưa thể cập nhật đơn nháp lúc này.");
    } finally {
      setBusy(false);
    }
  }

  function renderDraftOrder(draft, businessState) {
    state.currentDraft = draft || null;
    if (!draft || !(draft.items || []).length || draft.status === "CONFIRMED" || draft.status === "CANCELLED") {
      els.draftCard.classList.add("hidden");
      els.draftCard.classList.remove("price-warning");
      setDraftCollapsed(false);
      return;
    }

    els.draftCard.classList.remove("hidden");
    if (businessState === "PRICE_CHANGED") {
      els.draftCard.classList.add("price-warning");
    } else {
      els.draftCard.classList.remove("price-warning");
    }
    const statusLabels = {
      COLLECTING: draft.awaiting_profile_confirmation
        ? "Chờ anh/chị xác nhận thông tin"
        : "Cần thêm thông tin",
      READY_TO_CONFIRM:
        businessState === "PRICE_CHANGED" ? "Giá vừa đổi, xem lại giúp em" : "Đủ thông tin, chờ xác nhận",
      CONFIRMING: "Đang đặt hàng",
      PENDING_VERIFY: "Đang kiểm tra đơn",
    };
    state.draftStatusText = statusLabels[draft.status] || draft.status;
    els.draftStatusBadge.textContent = state.draftStatusText;
    if (draft.status === "READY_TO_CONFIRM" || businessState === "PRICE_CHANGED") {
      setDraftCollapsed(false);
    } else if (state.draftCollapsed) {
      setDraftCollapsed(true);
    }

    const custGridHtml =
      '<div class="draft-customer-grid">' +
        draftField("Người nhận", draft.customer_name) +
        draftField("Số điện thoại", draft.customer_phone) +
        draftField("Địa chỉ", draft.shipping_address) +
      "</div>";

    const itemsHtml = (Array.isArray(draft.items) ? draft.items : [])
      .map(function (item) {
        const thumb = item.image_url
          ? '<img class="draft-item-thumb" data-src="' + escapeHtml(item.image_url) + '" alt="' + escapeHtml(item.product_name) + '" />'
          : "";
        return (
          '<div class="draft-item-row">' +
            '<div class="draft-item-left">' +
              thumb +
              '<span class="draft-item-name">' + escapeHtml(item.product_name) + " × " + Number(item.qty || 1) + "</span>" +
            "</div>" +
            '<div class="draft-item-right">' +
              '<span class="draft-item-price">' + formatVnd(item.line_total_vnd) + "</span>" +
              '<button type="button" class="draft-item-remove" data-remove-code="' + escapeHtml(item.product_code || "") + '" aria-label="Bỏ món ' + escapeHtml(item.product_name) + '" title="Bỏ món này">×</button>' +
            "</div>" +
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
            "<span>Tiền hàng</span>" +
            "<span>" + formatVnd(subtotalVnd) + "</span>" +
          "</div>" +
          (discountVnd > 0
            ? '<div class="draft-promo-row">' +
                "<span>Giảm giá" + voucherTag + "</span>" +
                "<strong>-" + formatVnd(discountVnd) + "</strong>" +
              "</div>"
            : '<div class="draft-promo-row">' +
                "<span>Ưu đãi</span>" +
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
        "<div class='draft-total'><span>" + (discountVnd > 0 ? "Còn lại" : "Tạm tính") + "</span><strong>" + formatVnd(totalVnd) + "</strong></div>" +
        "<p class='draft-ship'>Phí giao: " + escapeHtml(shipTxt) + "</p>" +
      "</div>";

    els.draftBody.innerHTML = itemsHtml + giftsHtml + promoHtml + summaryHtml + upsellHtml + custGridHtml;
    els.draftBody.querySelectorAll("img.draft-item-thumb[data-src]").forEach(function (el) {
      enqueueImageLoad(el, el.getAttribute("data-src"), { priority: true });
    });

    if (
      !draft.awaiting_profile_confirmation &&
      (draft.status === "READY_TO_CONFIRM" || draft.status === "PENDING_VERIFY")
    ) {
      els.btnConfirmOrder.classList.remove("hidden");
      els.btnConfirmOrder.textContent =
        draft.status === "PENDING_VERIFY" ? "Kiểm tra lại đơn" : "Xác nhận đặt hàng";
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
      updateTakeoverUI(data.human_takeover);
      renderFullHistory(data.messages || []);
      renderDraftOrder(data.draft_order);
    } catch (err) {
      els.statusDot.className = "status-dot offline";
      els.connectionLabel.textContent = "Mất kết nối";
      showError("Chưa kết nối được với shop. Anh/chị tải lại trang, hoặc gọi 0833.41.6868.");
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
      showError("Tin nhắn vượt quá giới hạn 1000 ký tự. Anh/chị chia nhỏ câu hỏi giúp em nhé.");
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
    syncComposer();
    clearPendingImage();
    setBusy(true, attachedImage ? "Em đang xem ảnh" : "Em đang trả lời");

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
    syncComposer();
  });

  els.messageInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChatMessage(els.messageInput.value);
    }
  });

  els.btnNewSession.addEventListener("click", function () {
    const hasDraft = state.currentDraft && !els.draftCard.classList.contains("hidden");
    if (hasDraft && !window.confirm("Đơn đang đặt dở sẽ bị xóa. Anh/chị vẫn muốn bắt đầu lại?")) return;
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
  els.handoffModal.addEventListener("click", function (e) {
    if (e.target === els.handoffModal) els.handoffModal.classList.add("hidden");
  });

  els.btnCancelHandoff.addEventListener("click", function () {
    els.handoffModal.classList.add("hidden");
  });

  els.handoffForm.addEventListener("submit", handleHandoffSubmit);

  if (els.btnToggleDraft) {
    els.btnToggleDraft.addEventListener("click", function () {
      setDraftCollapsed(!state.draftCollapsed);
    });
  }
  if (els.btnDiscardDraft) {
    els.btnDiscardDraft.addEventListener("click", function () {
      discardDraftOrder(null);
    });
  }
  if (els.draftBody) {
    els.draftBody.addEventListener("click", function (e) {
      const btn = e.target.closest(".draft-item-remove");
      if (!btn) return;
      const code = btn.getAttribute("data-remove-code");
      if (code) discardDraftOrder(code);
    });
  }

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
    if (e.key === "Escape") els.handoffModal.classList.add("hidden");
    if (els.lightbox.classList.contains("hidden")) return;
    if (e.key === "Escape") closeLightbox();
    if (e.key === "ArrowLeft") els.btnPrevImg.click();
    if (e.key === "ArrowRight") els.btnNextImg.click();
  });

  const VN_FONT_RANGE =
    "U+0102-0103, U+0110-0111, U+0128-0129, U+0168-0169, U+01A0-01A1, U+01AF-01B0, " +
    "U+0300-0301, U+0303-0304, U+0308-0309, U+0323, U+0329, U+1EA0-1EF9, U+20AB";

  function delayMs(ms) {
    return new Promise(function (resolve) { setTimeout(resolve, ms); });
  }

  async function waitForImageQueueIdle() {
    let waited = 0;
    while ((activeImageLoads > 0 || imageLoadQueue.length > 0) && waited < 4000) {
      await delayMs(80);
      waited += 80;
    }
  }

  async function fetchFontBuffer(url) {
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        const resp = await fetch(url, { credentials: "same-origin" });
        if (resp.ok) return await resp.arrayBuffer();
      } catch (_) {
        // Thử lại khi cầu nối mạng tạm nghẽn
      }
      await delayMs(350 * (attempt + 1));
    }
    return null;
  }

  async function loadBrandFonts() {
    if (typeof FontFace !== "function" || !document.fonts) return;
    await delayMs(250);
    const weights = ["400", "700", "600", "500"];
    for (const weight of weights) {
      await waitForImageQueueIdle();
      const latinBuf = await fetchFontBuffer("/static/fonts/be-vietnam-pro-latin-" + weight + ".woff2");
      if (!latinBuf) continue;
      await delayMs(40);
      await waitForImageQueueIdle();
      const vnBuf = await fetchFontBuffer("/static/fonts/be-vietnam-pro-vietnamese-" + weight + ".woff2");
      if (!vnBuf) continue;
      try {
        const latinFace = new FontFace("Be Vietnam Pro", latinBuf, { weight: weight, style: "normal", display: "swap" });
        const vnFace = new FontFace("Be Vietnam Pro", vnBuf, { weight: weight, style: "normal", display: "swap", unicodeRange: VN_FONT_RANGE });
        await Promise.all([latinFace.load(), vnFace.load()]);
        document.fonts.add(latinFace);
        document.fonts.add(vnFace);
      } catch (_) {
        // Giữ font hệ thống đồng nhất nếu trình duyệt không hỗ trợ
      }
      await delayMs(40);
    }
  }

  loadShelf();
  initOrResetSession(false);
  loadBrandFonts();
  setInterval(pollLiveSessionUpdates, 3500);
})();
