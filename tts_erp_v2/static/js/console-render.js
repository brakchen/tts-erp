/* tts-erp operator console — row rendering helpers (console-render.js).
   Lossless split (2026-12-18) of static/js/console.js so no script exceeds
   800 lines: the rows, mirror-image cell, lightbox, empty/error rows and
   change-log/catalogue renderers moved here verbatim. Cross-script helpers
   ($, esc, html, statusLabel) are read from the shared window.TTSConsole
   object published by console.js; load both scripts before boot.
   Styling: Bootstrap 5 classes only — no custom stylesheet (2026-08-31).
   Strings: 中文界面 (2026-08-31). */

(() => {
  var TTS = (window.TTSConsole = window.TTSConsole || {});

  function fmtDate(iso) {
    if (!iso) return "";
    return iso.replace("T", " ").replace(/\.\d+Z$/, "Z");
  }

  // Short date for the catalogue's created / updated columns
  // (source timestamps are UTC; the operator's local timezone is what
  // the browser renders, so just clip the full fmtDate to date+time).
  function fmtShortDate(iso) {
    var d = fmtDate(iso);
    if (!d) return "—";
    return d;
  }

  // ---------- shared row rendering bits ----------
  function loadingRow() {
    return '<tr><td colspan="7" class="op-loading">加载中…</td></tr>';
  }
  function emptyRow(text) {
    return '<tr><td colspan="7" class="op-empty">' + text + "</td></tr>";
  }
  function errorRow(e, retry) {
    var tbody = TTS.$("#grid-rows");
    // 429 path: show a live countdown, then enable the manual retry link
    // once the bucket is expected to have room again. We deliberately do
    // NOT auto-fire the retry — if the user has navigated to a different
    // tab in the meantime, an auto-retry would clobber their current view.
    var ra = e && e.retryAfter;
    if (typeof ra === "number" && ra > 0) {
      var tr = document.createElement("tr");
      tbody.innerHTML = ""; // pi-lens-ignore: no-inner-html-js
      tbody.appendChild(tr);
      var startedAt = Date.now();
      function renderWaiting() {
        TTS.html(
          tr,
          '<td colspan="7" class="op-loading is-rate-limit">\u9650\u6d41\u4e2d\uff0c' +
            '<span class="rl-cd">' +
            ra +
            "</span>s \u540e\u53ef\u91cd\u8bd5</td>",
        );
      }
      function renderReady() {
        TTS.html(
          tr,
          '<td colspan="7" class="text-secondary small">\u9650\u6d41\u7a7a\u95f2\u00b7' +
            '<a href="#" data-retry>\u70b9\u51fb\u91cd\u8bd5</a></td>',
        );
        tr.querySelector("[data-retry]").addEventListener("click", (ev) => {
          ev.preventDefault();
          retry();
        });
      }
      renderWaiting();
      var iv = setInterval(() => {
        var remain = Math.max(
          0,
          ra - Math.floor((Date.now() - startedAt) / 1000),
        );
        var cd = tr.querySelector(".rl-cd");
        if (cd) cd.textContent = String(remain);
        if (remain <= 0) {
          clearInterval(iv);
          renderReady();
        }
      }, 1000);
      return;
    }
    // Non-429: original "重试" link behaviour.
    TTS.html(
      tbody,
      '<tr><td colspan="7" class="op-error">\u9519\u8bef\uff1a' +
        TTS.esc(e.message) +
        ' \u00b7 <a href="#" data-retry>\u91cd\u8bd5</a></td></tr>',
    );
    tbody.querySelector("[data-retry]").addEventListener("click", (ev) => {
      ev.preventDefault();
      retry();
    });
  }

  // Mirror image cell (2026-09-05 page-rework lane): the operator no
  // longer uploads supplier reference photos. The row shows the SPU's
  // TikTok main image mirrored into local MinIO (resolved server-side to
  // image_url). Missing / not-yet-mirrored rows render a fixed-size
  // fallback box instead of a broken <img>.
  function mirrorCellHtml(it) {
    var url = it.image_url;
    if (url) {
      return (
        '<img class="op-mirror-thumb" data-zoom="' +
        TTS.esc(url) +
        '" src="' +
        TTS.esc(url) +
        '" alt="" title="点击放大">'
      );
    }
    return '<span class="op-img-fallback" title="主图未同步/镜像未完成"></span>';
  }

  // If a mirror <img> fails to load at render time (presigned URL
  // expired / object missing), swap it for the same fixed-size fallback
  // so the grid never shows a broken image.
  function bindMirrorErrorFallback(tr) {
    var imgs = tr.querySelectorAll("img.op-mirror-thumb");
    imgs.forEach((img) => {
      img.addEventListener("error", () => {
        var holder = document.createElement("span");
        holder.className = "op-img-fallback";
        holder.title = "镜像图加载失败";
        if (img.parentNode) img.parentNode.replaceChild(holder, img);
      });
    });
  }

  // Lightbox: click the row image to open a full-screen overlay; click
  // the overlay background (not the enlarged image itself, nor × / Esc)
  // to close. One shared overlay per page.
  var _lightbox = null;
  function openLightbox(url) {
    if (!url) return;
    if (!_lightbox) {
      _lightbox = document.createElement("div");
      _lightbox.className = "op-lightbox";
      // Build children via DOM API — no innerHTML (static template, and
      // keeps the audit surface free of innerHTML sinks).
      var close = document.createElement("button");
      close.type = "button";
      close.className = "op-lightbox-close";
      close.setAttribute("aria-label", "关闭");
      close.textContent = "×";
      var lightImg = document.createElement("img");
      lightImg.alt = "";
      _lightbox.appendChild(close);
      _lightbox.appendChild(lightImg);
      // Only a click on the backdrop closes — a click on the enlarged
      // image itself stops propagation so the operator can pan/zoom
      // without accidentally dismissing the preview.
      _lightbox.addEventListener("click", (ev) => {
        if (ev.target === _lightbox) closeLightbox();
      });
      lightImg.addEventListener("click", (ev) => {
        ev.stopPropagation();
      });
      close.addEventListener("click", (ev) => {
        ev.stopPropagation();
        closeLightbox();
      });
      document.body.appendChild(_lightbox);
    }
    _lightbox.querySelector("img").src = url;
    _lightbox.classList.add("is-open");
    document.addEventListener("keydown", _lightboxEsc);
  }
  function closeLightbox() {
    if (!_lightbox) return;
    _lightbox.classList.remove("is-open");
    _lightbox.querySelector("img").src = "";
    document.removeEventListener("keydown", _lightboxEsc);
  }
  function _lightboxEsc(ev) {
    if (ev.key === "Escape") closeLightbox();
  }

  function renderRecentRows(items) {
    var tbody = TTS.$("#grid-rows");
    TTS.html(tbody, "");
    if (!items.length) {
      TTS.html(tbody, emptyRow("该店铺暂无提交记录。"));
      return;
    }
    items.forEach((it) => {
      var tr = document.createElement("tr");
      var prevTxt = it.prev_unit_cost == null ? "—" : TTS.esc(it.prev_unit_cost);
      var curTxt = TTS.esc(it.unit_cost);
      TTS.html(
        tr,
        '<td class="op-td-sku" data-label="变更时间" title="' +
          TTS.esc(it.created_at || "") +
          '">' +
          TTS.esc(fmtDate(it.created_at)) +
          "</td>" +
          '<td class="op-td-sku" data-label="SPU" title="' +
          TTS.esc(it.spu_id || "") +
          '">' +
          TTS.esc(it.spu_id || "—") +
          "</td>" +
          '<td class="op-td-title" data-label="标题">' +
          TTS.esc(it.title || "") +
          "</td>" +
          '<td class="op-td-cost" data-label="变更前">' +
          prevTxt +
          "</td>" +
          '<td class="op-td-cost op-td-new-cost" data-label="变更后">' +
          curTxt +
          "</td>" +
          '<td class="op-td-sku" data-label="货币">' +
          TTS.esc(it.currency || "—") +
          "</td>" +
          '<td data-label="备注">' +
          TTS.esc(it.note || "") +
          "</td>",
      );
      tbody.appendChild(tr);
    });
  }

  function renderAllRows(items) {
    var tbody = TTS.$("#grid-rows");
    TTS.html(tbody, "");
    if (!items.length) {
      TTS.html(tbody, emptyRow("该店铺暂无 SPU。"));
      return;
    }
    items.forEach((it) => {
      var tr = document.createElement("tr");
      // spu_id doubles as the POST key (the backend resolves it to the
      // internal pk); we also stash the SPU's current effective cost so
      // the dirty check can compare the edited value against it.
      tr.dataset.ext = it.spu_id || "";
      tr.dataset.origCost = it.unit_cost == null ? "" : String(it.unit_cost);
      tr.dataset.origCurrency = it.currency || "CNY";
      var currency = it.currency || "CNY";
      var costCell;
      // A collect-box list price must never prefill a manual purchase cost.
      if (it.unit_cost == null) {
        costCell =
          '<span class="op-cost-input" title="输入成本后点提交全部">' +
          '<input type="number" class="op-input-cost" step="0.0001" min="0.0001" data-k="unit_cost" placeholder="缺" aria-label="单位成本">' +
          '<span class="op-currency-fixed" aria-label="货币">CNY</span>' +
          "</span>";
      } else {
        // Existing cost: pre-filled input + its currency badge. Editing
        // the number re-files under the SAME currency (the operator is
        // correcting a value, not changing units). CNY is the page's
        // fixed entry currency, so an existing VND/… row keeps its own.
        costCell =
          '<span class="op-cost-input" title="编辑成本后点提交全部">' +
          '<input type="number" class="op-input-cost" step="0.0001" min="0.0001" data-k="unit_cost" value="' +
          TTS.esc(String(it.unit_cost)) +
          '" aria-label="单位成本">' +
          '<span class="op-currency-fixed" aria-label="货币">' +
          TTS.esc(currency) +
          "</span>" +
          "</span>";
      }
      TTS.html(
        tr,
        '<td class="op-td-sku" data-label="SPU" title="' +
          TTS.esc(it.spu_id || "") +
          '">' +
          TTS.esc(it.spu_id || "—") +
          "</td>" +
          '<td class="op-td-title" data-label="标题">' +
          TTS.esc(it.title || "") +
          "</td>" +
          '<td class="op-td-sku" data-label="状态">' +
          TTS.esc(TTS.statusLabel(it.status)) +
          "</td>" +
          '<td class="op-td-cost" data-label="成本">' +
          costCell +
          '<span class="row-status" aria-live="polite"></span>' +
          "</td>" +
          '<td class="op-td-sku" data-label="创建" title="' +
          TTS.esc(it.source_created_at || "") +
          '">' +
          TTS.esc(fmtShortDate(it.source_created_at)) +
          "</td>" +
          '<td class="op-td-sku" data-label="更新" title="' +
          TTS.esc(it.source_updated_at || "") +
          '">' +
          TTS.esc(fmtShortDate(it.source_updated_at)) +
          "</td>" +
          '<td data-label="图片">' +
          mirrorCellHtml(it) +
          "</td>",
      );
      bindMirrorErrorFallback(tr);
      var zoom = tr.querySelector("[data-zoom]");
      if (zoom) {
        zoom.addEventListener("click", (ev) => {
          ev.preventDefault();
          openLightbox(zoom.getAttribute("data-zoom"));
        });
      }
      // Dirty tracking: any change to the cost input lights the row up
      // and makes it eligible for 提交全部.
      var input = tr.querySelector('input[data-k="unit_cost"]');
      if (input) {
        input.addEventListener("input", () => {
          var raw = input.value.trim();
          var changed = raw !== tr.dataset.origCost;
          tr.classList.toggle("is-dirty", changed);
          if (changed) {
            tr.classList.add("table-active");
          } else {
            tr.classList.remove("table-active");
          }
        });
      }
      tbody.appendChild(tr);
    });
  }

  // ---------- shared with console.js (window.TTSConsole) ----------
  TTS.loadingRow = loadingRow;
  TTS.emptyRow = emptyRow;
  TTS.errorRow = errorRow;
  TTS.renderRecentRows = renderRecentRows;
  TTS.renderAllRows = renderAllRows;
})();
