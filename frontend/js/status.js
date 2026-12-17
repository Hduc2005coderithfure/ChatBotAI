(function () {
  "use strict";

  var STATUS_TEXT = { ok: "Hoạt động", warn: "Cần chú ý", error: "Lỗi", off: "Chưa bật" };
  var TESTS = [
    { id: "brain1", title: "Bộ não 1: luật cục bộ", desc: "Trả lời bằng dữ liệu sản phẩm và chính sách có sẵn." },
    { id: "qwen", title: "Bộ não 2: Qwen", desc: "Hỏi Qwen như khách thật: kèm dữ liệu sản phẩm, chính sách, khuyến mãi và hậu kiểm." },
    { id: "gemini", title: "Bộ não 3: Gemini", desc: "Hỏi Gemini như khách thật: kèm dữ liệu sản phẩm, chính sách, khuyến mãi và hậu kiểm." },
    { id: "messenger", title: "Giả lập tin nhắn Messenger", desc: "Đi qua webhook Facebook như khách thật, không gửi ra ngoài." },
    { id: "evaluate", title: "Chấm điểm bộ câu hỏi mẫu", desc: "Chạy toàn bộ golden_test_cases.json qua bộ não cục bộ." }
  ];

  var $ = function (id) { return document.getElementById(id); };

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function pill(status, label) {
    var s = STATUS_TEXT[status] ? status : "off";
    return '<span class="pill pill-' + s + '"><i class="dot dot-' + s + '"></i>' + esc(label || STATUS_TEXT[s]) + "</span>";
  }

  function runningPill() {
    return '<span class="pill pill-off pill-running"><i class="dot dot-off"></i>Đang chạy…</span>';
  }

  function formatTime(iso) {
    var d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    return d.toLocaleTimeString("vi-VN") + " " + d.toLocaleDateString("vi-VN");
  }

  var countdownTimer = null;

  function detailHtml(it) {
    var html = esc(it.detail);
    var secs = parseInt(it.circuit_seconds, 10);
    if (secs > 0) {
      html = html.replace(/còn \d+ giây/, 'còn <b data-countdown="' + secs + '">' + secs + "</b> giây");
    }
    return html;
  }

  function startCountdowns() {
    if (countdownTimer) clearInterval(countdownTimer);
    countdownTimer = setInterval(function () {
      var nodes = document.querySelectorAll("[data-countdown]");
      if (!nodes.length) { clearInterval(countdownTimer); countdownTimer = null; return; }
      nodes.forEach(function (el) {
        var left = parseInt(el.getAttribute("data-countdown"), 10) - 1;
        if (left <= 0) {
          el.parentNode.textContent = "Đã hết thời gian tạm ngắt, Qwen sẽ được gọi lại ở câu hỏi kế tiếp. Bấm “Kiểm tra lại” để cập nhật.";
        } else {
          el.setAttribute("data-countdown", left);
          el.textContent = left;
        }
      });
    }, 1000);
  }

  function renderStatus(data) {
    ["ok", "warn", "error", "off"].forEach(function (k) {
      $("sum-" + k).textContent = data.summary[k] || 0;
    });
    $("updated").textContent =
      "Cập nhật lúc " + formatTime(data.generated_at) +
      (data.live ? " · đã thử kết nối thật" : " · chỉ đọc cấu hình, chưa thử kết nối");

    $("groups").innerHTML = data.groups.map(function (g) {
      return '<article class="group"><h2>' + esc(g.title) + "</h2>" +
        g.items.map(function (it) {
          return '<div class="row" id="item-' + esc(it.id) + '">' +
            "<div>" + pill(it.status, it.status_label) + "</div>" +
            "<div>" +
              '<div class="row-name">' + esc(it.name) + "</div>" +
              '<div class="row-detail">' + detailHtml(it) + "</div>" +
              (it.fix ? '<div class="row-fix">' + esc(it.fix) + "</div>" : "") +
            "</div></div>";
        }).join("") +
        "</article>";
    }).join("");
    startCountdowns();
  }

  async function loadStatus() {
    var btn = $("btn-refresh");
    btn.disabled = true;
    btn.textContent = "Đang kiểm tra…";
    $("load-error").classList.add("hidden");
    try {
      var live = $("live-toggle").checked ? "1" : "0";
      var res = await fetch("/api/v1/system/status?live=" + live, { cache: "no-store" });
      var data = await res.json();
      if (!res.ok) throw new Error((data.detail && data.detail.message) || ("HTTP " + res.status));
      renderStatus(data);
    } catch (err) {
      $("load-error").textContent = "Không lấy được trạng thái: " + err.message;
      $("load-error").classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Kiểm tra lại";
    }
  }

  function renderTests() {
    $("test-list").innerHTML = TESTS.map(function (t) {
      return '<div class="test" id="test-' + t.id + '">' +
        '<div class="test-head"><div>' +
          '<div class="test-title">' + esc(t.title) + "</div>" +
          '<div class="test-desc">' + esc(t.desc) + "</div>" +
        "</div>" +
        '<button type="button" class="btn btn-small" data-test="' + t.id + '">Chạy thử</button></div>' +
        '<div class="test-result" id="result-' + t.id + '"></div></div>';
    }).join("");
  }

  function renderResult(box, r) {
    var html = "<div>" + pill(r.status) + " " + esc(r.summary) +
      ' <span class="test-desc">(' + (r.duration_ms || 0) + " ms)</span></div>";
    if (r.reply) html += '<div class="reply">' + esc(r.reply) + "</div>";
    var d = r.details || {};
    if (d.business_state) html += '<div class="test-desc">Trạng thái nghiệp vụ: ' + esc(d.business_state) + "</div>";
    if (d.note) html += '<div class="test-desc">' + esc(d.note) + "</div>";
    if (d.failed && d.failed.length) {
      html += "<div>Câu chưa đạt:</div><ul>" + d.failed.map(function (f) {
        return "<li>" + esc(f.query) + ' <span class="test-desc">(' + esc(f.actual_state) + ")</span></li>";
      }).join("") + "</ul>";
    }
    box.innerHTML = html;
  }

  async function runTest(id) {
    var box = $("result-" + id);
    var btn = document.querySelector('[data-test="' + id + '"]');
    btn.disabled = true;
    box.innerHTML = runningPill();
    try {
      var res = await fetch("/api/v1/system/tests/" + id, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: $("test-message").value })
      });
      var data = await res.json();
      if (!res.ok) throw new Error((data.detail && data.detail.message) || ("HTTP " + res.status));
      renderResult(box, data);
    } catch (err) {
      box.innerHTML = pill("error") + " " + esc(err.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function runAll() {
    var btn = $("btn-run-all");
    btn.disabled = true;
    for (var i = 0; i < TESTS.length; i++) {
      await runTest(TESTS[i].id);
    }
    btn.disabled = false;
  }

  renderTests();
  $("btn-refresh").addEventListener("click", loadStatus);
  $("live-toggle").addEventListener("change", loadStatus);
  $("btn-run-all").addEventListener("click", runAll);
  $("test-list").addEventListener("click", function (e) {
    var btn = e.target.closest("[data-test]");
    if (btn) runTest(btn.getAttribute("data-test"));
  });
  loadStatus();
})();
