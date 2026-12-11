/* Interaksi ringan: polling progres, tab provider, modal CRUD + test koneksi. */
(function () {
  'use strict';

  function pollJob() {
    var box = document.getElementById('job-live');
    if (!box) return;
    var id = box.getAttribute('data-job');
    if (!id) return;
    fetch('/batches/jobs/' + id, { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var bar = document.getElementById('job-bar');
        var txt = document.getElementById('job-step');
        var st = document.getElementById('job-status');
        if (bar) bar.style.width = (d.progress || 0) + '%';
        if (txt) txt.textContent = d.step || '-';
        if (st) st.textContent = d.status;
        if (d.error) {
          var e = document.getElementById('job-error');
          if (e) { e.textContent = d.error; e.style.display = 'block'; }
        }
        if (d.status === 'done' || d.status === 'error' || d.status === 'cancelled') {
          setTimeout(function () { location.reload(); }, 900);
        } else {
          setTimeout(pollJob, 1200);
        }
      })
      .catch(function () { setTimeout(pollJob, 2500); });
  }

  function syncKeyField() {
    var tanpa = document.getElementById('f-tanpa');
    var key = document.getElementById('f-key');
    var btn = document.getElementById('toggle-key');
    if (!tanpa || !key) return;
    key.disabled = tanpa.checked;
    if (btn) btn.disabled = tanpa.checked;
    if (tanpa.checked) {
      key.value = '';
      key.type = 'password';
      if (btn) btn.textContent = 'Tampilkan';
    }
  }

  window.bukaModal = function (kind, id, name, type, base, model, voice, lang, priority, enabled, tanpa, keyHint) {
    var modal = document.getElementById('provider-modal');
    var form = document.getElementById('provider-form');
    if (!modal || !form) return;
    form.reset();
    form.dataset.id = id || '';
    form.action = id ? '/providers/' + id + '/update' : '/providers/create';
    document.getElementById('modal-title').textContent = id ? 'Edit provider' : 'Tambah provider ' + kind.toUpperCase();
    document.getElementById('f-kind').value = kind || 'tts';
    document.getElementById('f-name').value = name || '';
    document.getElementById('f-type').value = type ||
      (kind === 'llm' ? '9router' : (kind === 'image' ? 'pexels' : 'voxcpm'));
    document.getElementById('f-base').value = base || '';
    document.getElementById('f-model').value = model || '';
    document.getElementById('f-voice').value = voice || '';
    document.getElementById('f-lang').value = lang || 'id-ID';
    document.getElementById('f-priority').value = priority || 100;
    document.getElementById('f-enabled').checked = enabled !== false;
    document.getElementById('f-tanpa').checked = tanpa === true;
    var isImage = kind === 'image';
    ['f-base-wrap', 'f-mv-wrap', 'f-lang-wrap'].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.style.display = isImage ? 'none' : '';
    });
    var keyHintEl = document.getElementById('key-hint');
    if (keyHintEl) {
      keyHintEl.textContent = isImage
        ? 'Tempel API key gratis dari Pexels/Pixabay. Key disimpan terenkripsi di database.'
        : 'Key disimpan terenkripsi di database. Kosong = tanpa autentikasi.';
    }
    document.getElementById('f-key').value = '';
    document.getElementById('f-key').placeholder = id && keyHint
      ? 'Tersimpan: ' + keyHint + ' (kosongkan untuk mempertahankan)'
      : 'Biarkan kosong untuk endpoint tanpa key';
    var test = document.getElementById('modal-test');
    if (test) { test.style.display = 'none'; test.textContent = ''; }
    syncKeyField();
    modal.showModal();
  };

  window.tutupModal = function () {
    var modal = document.getElementById('provider-modal');
    if (modal) modal.close();
  };

  window.toggleKey = function () {
    var key = document.getElementById('f-key');
    var btn = document.getElementById('toggle-key');
    if (!key) return;
    var toText = key.type === 'password';
    key.type = toText ? 'text' : 'password';
    if (btn) btn.textContent = toText ? 'Sembunyikan' : 'Tampilkan';
  };

  window.testDraft = function () {
    var form = document.getElementById('provider-form');
    var out = document.getElementById('modal-test');
    var btn = document.getElementById('btn-test');
    if (!form || !out) return;
    var fd = new FormData(form);
    var payload = {
      existing_id: form.dataset.id || 0,
      kind: fd.get('kind'),
      type: fd.get('type'),
      base_url: fd.get('base_url') || '',
      model: fd.get('model') || '',
      voice: fd.get('voice') || '',
      language_code: fd.get('language_code') || '',
      api_key: fd.get('api_key') || '',
      tanpa_api_key: fd.get('tanpa_api_key') ? true : false
    };
    if (btn) btn.disabled = true;
    out.style.display = 'block';
    out.className = 'notice';
    out.textContent = 'Menguji koneksi...';
    fetch('/providers/test-draft', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        out.className = d.ok ? 'notice' : 'notice err';
        out.textContent = (d.ok ? '✓ OK — ' : '✗ GAGAL — ') + (d.detail || '');
      })
      .catch(function (e) {
        out.className = 'notice err';
        out.textContent = '✗ GAGAL — ' + e;
      })
      .finally(function () { if (btn) btn.disabled = false; });
  };

  document.addEventListener('DOMContentLoaded', function () {
    pollJob();
    var modeTabs = document.querySelectorAll('.mode-tabs .tab');
    var modePanels = document.querySelectorAll('[data-panel]');
    var startForm = document.getElementById('start-form');
    function setMode(mode) {
      modeTabs.forEach(function (b) {
        b.classList.toggle('on', b.getAttribute('data-mode') === mode);
      });
      modePanels.forEach(function (p) {
        p.hidden = p.getAttribute('data-panel') !== mode;
      });
      if (startForm) {
        startForm.action = mode === 'import' ? '/batches/import' : '/batches/create';
      }
    }
    modeTabs.forEach(function (b) {
      b.addEventListener('click', function () { setMode(b.getAttribute('data-mode')); });
    });
    setMode(location.hash === '#import' ? 'import' : 'ai');

    var nicheSelect = document.getElementById('niche_id');
    var nicheError = document.getElementById('niche-error');
    var templateLink = document.getElementById('template-link');
    function syncTemplateLink() {
      if (!templateLink || !nicheSelect) return;
      var id = nicheSelect.value || '';
      templateLink.href = '/batches/import/template.xlsx' +
        (id ? '?niche_id=' + encodeURIComponent(id) : '');
    }
    function validateNiche(show) {
      if (!nicheSelect) return true;
      var ok = !!nicheSelect.value;
      if (nicheError) nicheError.hidden = ok;
      nicheSelect.classList.toggle('invalid', !ok && show);
      return ok;
    }
    if (nicheSelect) {
      nicheSelect.addEventListener('change', function () {
        validateNiche(false);
        syncTemplateLink();
      });
      syncTemplateLink();
    }
    if (startForm) {
      startForm.addEventListener('submit', function (e) {
        if (!validateNiche(true)) {
          e.preventDefault();
          nicheSelect.focus();
          if (nicheSelect.scrollIntoView) {
            nicheSelect.scrollIntoView({ behavior: 'smooth', block: 'center' });
          }
        }
      });
    }

    var tanpa = document.getElementById('f-tanpa');
    if (tanpa) tanpa.addEventListener('change', syncKeyField);
    var spv = document.getElementById('soal_per_video');
    var jv = document.getElementById('jumlah_video');
    var hint = document.getElementById('total-hint');
    function updateTotal() {
      if (!spv || !jv || !hint) return;
      var a = parseInt(spv.value || 1, 10);
      var b = parseInt(jv.value || 1, 10);
      hint.innerHTML = 'Total <strong>' + (a * b) + ' soal</strong> → ' + b + ' video × ' + a + ' soal';
    }
    if (spv) spv.addEventListener('input', updateTotal);
    if (jv) jv.addEventListener('input', updateTotal);
    updateTotal();

    var tagInput = document.getElementById('tagline-input');
    var tagPreview = document.getElementById('tagline-preview');
    function updateTaglinePreview() {
      if (!tagInput || !tagPreview) return;
      tagPreview.textContent = '';
      var parts = tagInput.value.split(/[|\n]/).map(function (s) { return s.trim(); })
        .filter(function (s) { return s.length; }).slice(0, 3);
      if (!parts.length) {
        var empty = document.createElement('span');
        empty.className = 'hint';
        empty.textContent = 'Pratinjau tagline muncul di sini';
        tagPreview.appendChild(empty);
        return;
      }
      parts.forEach(function (part) {
        var m = part.match(/^(\d+)\s+(.+)$/);
        var line = document.createElement('div');
        line.className = 'line';
        if (m) {
          var badge = document.createElement('span');
          badge.className = 'num';
          badge.textContent = m[1];
          line.appendChild(badge);
          var text = document.createElement('span');
          text.textContent = m[2];
          line.appendChild(text);
        } else {
          var text2 = document.createElement('span');
          text2.textContent = part;
          line.appendChild(text2);
        }
        tagPreview.appendChild(line);
      });
    }
    if (tagInput) tagInput.addEventListener('input', updateTaglinePreview);
    updateTaglinePreview();
    document.querySelectorAll('[data-test-provider]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = btn.getAttribute('data-test-provider');
        var out = document.getElementById('test-' + id);
        btn.disabled = true;
        if (out) out.textContent = 'Menguji...';
        fetch('/providers/' + id + '/test', { method: 'POST' })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (out) {
              out.textContent = (d.ok ? 'OK: ' : 'GAGAL: ') + (d.detail || '');
              out.style.color = d.ok ? 'var(--mint)' : 'var(--danger)';
            }
          })
          .catch(function (e) { if (out) out.textContent = 'GAGAL: ' + e; })
          .finally(function () { btn.disabled = false; });
      });
    });
    document.querySelectorAll('select[data-target]').forEach(function (s) {
      s.addEventListener('change', function () {
        if (!s.value) return;
        var t = document.querySelector('input[name="' + s.getAttribute('data-target') + '"]');
        if (t) t.value = s.value;
      });
    });
    document.querySelectorAll('[data-copy]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var id = btn.getAttribute('data-copy');
        var src = document.getElementById(id);
        if (!src) return;
        var text = src.textContent.trim();
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(function () {
            var old = btn.textContent;
            btn.textContent = '✓ Tersalin';
            setTimeout(function () { btn.textContent = old; }, 1400);
          });
        }
      });
    });
    document.querySelectorAll('[data-confirm]').forEach(function (el) {
      el.addEventListener('submit', function (e) {
        if (!confirm(el.getAttribute('data-confirm') || 'Yakin?')) e.preventDefault();
      });
    });
  });
})();
