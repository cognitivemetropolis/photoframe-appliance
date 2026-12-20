const MAX_FILES = 20;
const MAX_TOTAL_BYTES = 500 * 1024 * 1024;
const GALLERY_PAGE_SIZE = 40;

const picker = document.getElementById('picker');
const pickerHint = document.getElementById('pickerHint');
const previewSection = document.getElementById('previewSection');
const preview = document.getElementById('preview');
const btn = document.getElementById('btn');
const progressWrap = document.getElementById('progressWrap');
const progressFill = document.getElementById('progressFill');
const progressText = document.getElementById('progressText');
const status = document.getElementById('status');
const gallery = document.getElementById('gallery');
const galleryNewer = document.getElementById('galleryNewer');
const galleryOlder = document.getElementById('galleryOlder');
const galleryPageLabel = document.getElementById('galleryPageLabel');

let retryQueue = null;
let objectUrls = [];
let galleryOffset = 0;
let galleryRequestId = 0;

function setStatus(msg, cls) {
  status.textContent = msg;
  status.className = 'status' + (cls ? ' ' + cls : '');
}

function setProgress(pct) {
  progressFill.style.width = pct + '%';
  progressText.textContent = pct + '%';
}

function resetSelection() {
  retryQueue = null;
  picker.value = '';
  preview.innerHTML = '';
  objectUrls.forEach(u => URL.revokeObjectURL(u));
  objectUrls = [];
  previewSection.classList.add('hidden');
  pickerHint.textContent = 'No files selected';
  pickerHint.classList.remove('err');
  btn.disabled = true;
  btn.textContent = 'Upload';
  progressWrap.classList.add('hidden');
  setProgress(0);
}

picker.addEventListener('change', () => {
  objectUrls.forEach(u => URL.revokeObjectURL(u));
  objectUrls = [];
  preview.innerHTML = '';

  const files = Array.from(picker.files || []);

  if (files.length === 0) {
    resetSelection();
    return;
  }

  if (files.length > MAX_FILES) {
    pickerHint.textContent = `Too many! Select up to ${MAX_FILES} photos.`;
    pickerHint.classList.add('err');
    previewSection.classList.add('hidden');
    btn.disabled = true;
    picker.value = '';
    return;
  }

  const totalBytes = files.reduce((sum, file) => sum + file.size, 0);
  if (totalBytes > MAX_TOTAL_BYTES) {
    const selectedMB = Math.ceil(totalBytes / (1024 * 1024));
    pickerHint.textContent = `Selected photos total ${selectedMB} MB. The limit is 500 MB; choose fewer photos.`;
    pickerHint.classList.add('err');
    previewSection.classList.add('hidden');
    btn.disabled = true;
    picker.value = '';
    return;
  }

  const selectedMB = Math.max(1, Math.ceil(totalBytes / (1024 * 1024)));
  pickerHint.textContent = `${files.length} photo${files.length > 1 ? 's' : ''} selected (${selectedMB} MB of 500 MB)`;
  pickerHint.classList.remove('err');
  previewSection.classList.remove('hidden');
  btn.disabled = false;
  btn.textContent = 'Upload';
  setStatus('');
  progressWrap.classList.add('hidden');

  for (const f of files) {
    const url = URL.createObjectURL(f);
    objectUrls.push(url);
    const img = document.createElement('img');
    img.src = url;
    img.alt = f.name;
    preview.appendChild(img);
  }
});

btn.addEventListener('click', upload);

function postOne(file, onUploaded) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/upload');

    // Safari on iOS fires few or no upload-progress events for one large
    // multipart body, so progress is driven per file: bytes of finished files
    // plus whatever this file reports.
    xhr.upload.addEventListener('progress', (e) => {
      if (e.lengthComputable) onUploaded(e.loaded);
    });

    xhr.addEventListener('load', () => {
      let body = null;
      try { body = JSON.parse(xhr.responseText); } catch {}
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(body);
      } else {
        reject(new Error(body && body.detail ? body.detail : `Upload failed (${xhr.status})`));
      }
    });
    xhr.addEventListener('error', () => reject(new Error('Network error')));

    const fd = new FormData();
    fd.append('files', file);
    xhr.send(fd);
  });
}

async function upload() {
  const files = retryQueue || Array.from(picker.files || []);
  if (!files.length) return;

  const totalBytes = files.reduce((sum, f) => sum + f.size, 0) || 1;
  let doneBytes = 0;
  let uploaded = 0;

  btn.disabled = true;
  progressWrap.classList.remove('hidden');
  setProgress(0);
  setStatus('');

  for (let i = 0; i < files.length; i++) {
    const file = files[i];
    btn.textContent = files.length > 1 ? `Uploading ${i + 1} of ${files.length}...` : 'Uploading...';
    setProgress(Math.round(doneBytes / totalBytes * 100));

    try {
      await postOne(file, (loaded) => {
        const sent = doneBytes + Math.min(loaded, file.size);
        setProgress(Math.min(99, Math.round(sent / totalBytes * 100)));
      });
    } catch (err) {
      progressWrap.classList.add('hidden');
      const where = `${file.name}: ${err.message}`;
      setStatus(uploaded ? `${where} (${uploaded} already saved)` : where, 'err');
      btn.textContent = uploaded ? 'Upload more' : 'Try again';
      btn.disabled = false;
      if (uploaded) {
        retryQueue = files.slice(uploaded);
        refreshGallery();
      }
      return;
    }

    uploaded += 1;
    doneBytes += file.size;
    setProgress(Math.round(doneBytes / totalBytes * 100));
  }

  progressWrap.classList.add('hidden');
  setStatus(`Uploaded ${uploaded} photo${uploaded > 1 ? 's' : ''}!`, 'ok');
  resetSelection();
  refreshGallery();
}

async function refreshGallery(options = {}) {
  const photosSection = document.getElementById('section-photos');
  if (!gallery || !photosSection || !photosSection.classList.contains('is-active')) return;

  try {
    const requestId = ++galleryRequestId;
    const r = await fetch(
      `/uploads?limit=${GALLERY_PAGE_SIZE}&offset=${galleryOffset}`,
      { cache: 'no-store' }
    );
    if (!r.ok) return;
    const data = await r.json();
    if (requestId !== galleryRequestId) return;
    const items = data.uploads || [];
    const total = Number(data.total) || 0;

    if (options.afterDelete && !items.length && galleryOffset > 0) {
      galleryOffset = Math.max(0, galleryOffset - GALLERY_PAGE_SIZE);
      return refreshGallery();
    }
    if (galleryOffset >= total && galleryOffset > 0) {
      galleryOffset = total > 0
        ? Math.floor((total - 1) / GALLERY_PAGE_SIZE) * GALLERY_PAGE_SIZE
        : 0;
      return refreshGallery();
    }

    const first = items.length ? galleryOffset + 1 : 0;
    const last = Math.min(galleryOffset + items.length, total);
    if (galleryPageLabel) {
      galleryPageLabel.textContent = total ? `${first}–${last} of ${total}` : '0 of 0';
    }
    if (galleryNewer) galleryNewer.disabled = galleryOffset === 0;
    if (galleryOlder) galleryOlder.disabled = galleryOffset + items.length >= total;

    gallery.innerHTML = '';
    if (!items.length) {
      const empty = document.createElement('p');
      empty.className = 'empty';
      empty.textContent = 'No uploads yet.';
      gallery.appendChild(empty);
      return;
    }
    for (const u of items) {
      const card = document.createElement('div');
      card.className = 'photo-card';

      const img = document.createElement('img');
      img.src = u.url;
      img.alt = u.filename;
      img.loading = 'lazy';
      card.appendChild(img);

      const filename = document.createElement('span');
      filename.className = 'filename';
      filename.textContent = u.filename;
      card.appendChild(filename);

      const deleteButton = document.createElement('button');
      deleteButton.type = 'button';
      deleteButton.className = 'photo-delete';
      deleteButton.textContent = 'Delete';
      deleteButton.addEventListener('click', async () => {
        if (!await confirmAction(`Delete ${u.filename}? This cannot be undone.`)) return;
        try {
          const response = await fetch('/api/photos/' + encodeURIComponent(u.filename), {
            method: 'DELETE'
          });
          if (!response.ok) {
            throw new Error(await responseDetail(response, `Delete failed (${response.status})`));
          }

          await refreshGallery({ afterDelete: true });
          setElementStatus('photoStatus', `${u.filename} deleted`, 'ok');
        } catch (e) {
          setElementStatus('photoStatus', e.message || 'Delete failed', 'err');
        }
      });
      card.appendChild(deleteButton);
      gallery.appendChild(card);
    }
  } catch (e) {
    console.error('Gallery refresh failed', e);
  }
}

if (galleryNewer) {
  galleryNewer.addEventListener('click', () => {
    if (galleryOffset === 0) return;
    galleryOffset = Math.max(0, galleryOffset - GALLERY_PAGE_SIZE);
    refreshGallery();
  });
}

if (galleryOlder) {
  galleryOlder.addEventListener('click', () => {
    galleryOffset += GALLERY_PAGE_SIZE;
    refreshGallery();
  });
}

refreshGallery();
setInterval(refreshGallery, 5000);

function setElementStatus(id, message, type) {
  const element = document.getElementById(id);
  if (!element) return;
  element.textContent = message;
  element.className = 'status' + (type ? ' ' + type : '');
}

let currentSettings = null;

function renderSettings(data) {
  currentSettings = data;
  const displayInfo = document.getElementById('displayInfo');
  if (displayInfo) {
    let source = '';
    if (data.display.source === 'mosaic') source = ' (reported by the frame)';
    if (data.display.source === 'assumed') source = ' (assumed - the frame has not reported yet)';
    displayInfo.textContent = `Screen ${data.display.width}x${data.display.height}${source}`;
  }

  const layoutOptions = document.getElementById('layoutOptions');
  if (layoutOptions) {
    layoutOptions.textContent = '';
    for (const option of data.options || []) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'layout-option';
      if (data.layout && option.grid === data.layout.grid) button.classList.add('is-current');

      const shape = document.createElement('span');
      shape.className = 'shape';
      const tileShape = document.createElement('span');
      const aspect = option.aspect || [option.tile.width, option.tile.height];
      const aspectWidth = Number(aspect[0]) || 1;
      const aspectHeight = Number(aspect[1]) || 1;
      if (aspectWidth >= aspectHeight) {
        tileShape.style.width = '100%';
        tileShape.style.height = `${(aspectHeight / aspectWidth) * 100}%`;
      } else {
        tileShape.style.width = `${(aspectWidth / aspectHeight) * 100}%`;
        tileShape.style.height = '100%';
      }
      shape.appendChild(tileShape);
      button.appendChild(shape);

      const label = document.createElement('span');
      label.className = 'label';
      label.textContent = `${option.rows} x ${option.cols}`;
      button.appendChild(label);

      const dims = document.createElement('span');
      dims.className = 'dims';
      const tiles = option.cells === 1 ? '1 tile' : `${option.cells} tiles`;
      dims.textContent = `${tiles} - ${option.tile.width}x${option.tile.height} px`;
      button.appendChild(dims);

      if (option.best_fit) {
        const badge = document.createElement('span');
        badge.className = 'badge';
        badge.textContent = 'Best fit';
        button.appendChild(badge);
      }

      button.addEventListener('click', () => saveGrid(option.grid));
      layoutOptions.appendChild(button);
    }
  }

  const customGrid = document.getElementById('customGrid');
  if (customGrid) customGrid.value = data.layout.grid === 'auto' ? '' : data.layout.grid;
  const gapInput = document.getElementById('gapInput');
  if (gapInput) gapInput.value = data.layout.gap;
  const backgroundInput = document.getElementById('backgroundInput');
  if (backgroundInput) backgroundInput.value = data.layout.background;

  const behaviour = data.behaviour || {};
  const sleepDelay = document.getElementById('sleepDelay');
  if (sleepDelay) sleepDelay.value = behaviour.sleep_delay_s ?? 30;
  const changeCount = document.getElementById('changeCount');
  if (changeCount) changeCount.value = behaviour.change_count ?? 3;
  const changeInterval = document.getElementById('changeInterval');
  if (changeInterval) changeInterval.value = behaviour.change_interval_s ?? 20;
  const sensitivity = document.getElementById('sensitivity');
  if (sensitivity) sensitivity.value = behaviour.sensitivity ?? 'normal';
}

async function responseDetail(response, fallback) {
  try {
    const body = await response.json();
    if (body && body.detail) return body.detail;
  } catch (e) {}
  return fallback;
}

async function loadSettings() {
  try {
    const response = await fetch('/api/settings', { cache: 'no-store' });
    if (!response.ok) {
      setElementStatus('layoutStatus', await responseDetail(response, `Settings load failed (${response.status})`), 'err');
      return;
    }
    const data = await response.json();
    renderSettings(data);
  } catch (e) {
    setElementStatus('layoutStatus', 'Settings load failed', 'err');
  }
}

async function saveSettings(grid) {
  const customGrid = document.getElementById('customGrid');
  const gapInput = document.getElementById('gapInput');
  const backgroundInput = document.getElementById('backgroundInput');
  const sleepDelay = document.getElementById('sleepDelay');
  const changeCount = document.getElementById('changeCount');
  const changeInterval = document.getElementById('changeInterval');
  const sensitivity = document.getElementById('sensitivity');
  if (!customGrid || !gapInput || !backgroundInput || !sleepDelay || !changeCount || !changeInterval || !sensitivity) return;

  const payload = {
    grid: grid || 'auto',
    gap: parseInt(gapInput.value, 10),
    background: backgroundInput.value,
    sleep_delay_s: parseInt(sleepDelay.value, 10),
    change_interval_s: parseInt(changeInterval.value, 10),
    change_count: parseInt(changeCount.value, 10),
    sensitivity: sensitivity.value
  };
  try {
    const response = await fetch('/api/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (!response.ok) {
      const detail = await responseDetail(response, `Save failed (${response.status})`);
      setElementStatus('settingsStatus', detail, 'err');
      setElementStatus('layoutStatus', detail, 'err');
      return;
    }
    const data = await response.json();
    renderSettings(data);
    setElementStatus('settingsStatus', 'Saved. The frame updates within about five seconds.', 'ok');
    setElementStatus('layoutStatus', 'Saved. The frame updates within about five seconds.', 'ok');
  } catch (e) {
    setElementStatus('settingsStatus', 'Save failed', 'err');
    setElementStatus('layoutStatus', 'Save failed', 'err');
  }
}

function saveGrid(grid) {
  if (grid !== '' && grid !== 'auto' && !/^[0-9]+x[0-9]+$/.test(grid)) {
    setElementStatus('layoutStatus', 'Layout must look like 3x4 or be left empty for auto.', 'err');
    return;
  }
  saveSettings(grid);
}

const saveLayoutButton = document.getElementById('saveLayout');
if (saveLayoutButton) {
  saveLayoutButton.addEventListener('click', () => {
    const customGrid = document.getElementById('customGrid');
    if (!customGrid) return;
    const grid = customGrid.value.trim();
    if (grid !== '' && grid !== 'auto' && !/^[0-9]+x[0-9]+$/.test(grid)) {
      setElementStatus('layoutStatus', 'Layout must look like 3x4 or be left empty for auto.', 'err');
      return;
    }
    saveGrid(grid);
  });
}

const confirmDialog = document.getElementById('confirmDialog');
const confirmMessage = document.getElementById('confirmMessage');
const confirmDelete = document.getElementById('confirmDelete');
const confirmCancel = document.getElementById('confirmCancel');
let confirmDialogVersion = 0;
let activeConfirmCleanup = null;

function confirmAction(message) {
  if (!confirmDialog || !confirmMessage || !confirmDelete || !confirmCancel) {
    return Promise.resolve(false);
  }

  if (activeConfirmCleanup) activeConfirmCleanup(false);
  const requestVersion = ++confirmDialogVersion;
  confirmMessage.textContent = message;
  Object.assign(confirmDialog.style, {
    position: 'fixed',
    inset: '0',
    zIndex: '1000',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    padding: '16px',
    background: 'rgba(17, 17, 17, 0.55)'
  });
  confirmDialog.classList.remove('hidden');
  confirmDialog.hidden = false;

  return new Promise((resolve) => {
    let settled = false;

    const cleanup = (confirmed) => {
      if (settled) return;
      settled = true;
      confirmDelete.removeEventListener('click', onDelete);
      confirmCancel.removeEventListener('click', onCancel);
      confirmDialog.removeEventListener('click', onBackdrop);
      document.removeEventListener('keydown', onKeydown);
      if (requestVersion === confirmDialogVersion) {
        confirmDialog.classList.add('hidden');
        confirmDialog.hidden = true;
        confirmDialog.style.display = 'none';
        activeConfirmCleanup = null;
      }
      resolve(confirmed);
    };
    const onDelete = () => cleanup(true);
    const onCancel = () => cleanup(false);
    const onBackdrop = (event) => {
      if (event.target === confirmDialog) cleanup(false);
    };
    const onKeydown = (event) => {
      if (event.key === 'Escape') cleanup(false);
    };

    activeConfirmCleanup = cleanup;
    confirmDelete.addEventListener('click', onDelete);
    confirmCancel.addEventListener('click', onCancel);
    confirmDialog.addEventListener('click', onBackdrop);
    document.addEventListener('keydown', onKeydown);
    confirmDelete.focus();
  });
}

const codeDialog = document.getElementById('codeDialog');
const codeTitle = document.getElementById('codeTitle');
const codeMessage = document.getElementById('codeMessage');
const codeInput = document.getElementById('codeInput');
const codeShow = document.getElementById('codeShow');
const codeCancel = document.getElementById('codeCancel');
const codeConfirm = document.getElementById('codeConfirm');
let codeCountdown = null;
let activeCodeAction = null;
let activeCodeConfirm = null;
let codeDialogVersion = 0;

function clearCodeCountdown() {
  if (codeCountdown !== null) {
    clearInterval(codeCountdown);
    codeCountdown = null;
  }
}

function closeCodeDialog() {
  clearCodeCountdown();
  codeDialogVersion += 1;
  if (codeDialog) codeDialog.classList.add('hidden');
  activeCodeAction = null;
  activeCodeConfirm = null;
}

function openCodeDialog(action, title, confirmCallback) {
  if (!codeDialog || !codeTitle || !codeMessage || !codeInput || !codeConfirm) return;
  clearCodeCountdown();
  codeDialogVersion += 1;
  activeCodeAction = action;
  activeCodeConfirm = confirmCallback;
  codeTitle.textContent = title;
  codeMessage.textContent = '';
  codeMessage.className = 'status';
  codeInput.value = '';
  codeConfirm.disabled = true;
  codeDialog.classList.remove('hidden');
  codeInput.focus();
}

if (codeInput && codeConfirm) {
  codeInput.addEventListener('input', () => {
    codeConfirm.disabled = !/^\d{4}$/.test(codeInput.value);
  });
}

if (codeShow) {
  codeShow.addEventListener('click', async () => {
    if (!activeCodeAction) return;
    const requestVersion = codeDialogVersion;
    clearCodeCountdown();
    try {
      const response = await fetch('/api/code/request', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: activeCodeAction })
      });
      if (requestVersion !== codeDialogVersion) return;
      if (!response.ok) {
        setElementStatus('codeMessage', await responseDetail(response, `Code request failed (${response.status})`), 'err');
        return;
      }

      const message = 'Look at the frame - the code is displayed for 60 seconds.';
      let remaining = 60;
      setElementStatus('codeMessage', `${message} (${remaining}s remaining)`);
      codeCountdown = setInterval(() => {
        remaining -= 1;
        if (remaining <= 0) {
          clearCodeCountdown();
          setElementStatus('codeMessage', `${message} (display ended)`);
        } else {
          setElementStatus('codeMessage', `${message} (${remaining}s remaining)`);
        }
      }, 1000);
    } catch (e) {
      if (requestVersion !== codeDialogVersion) return;
      setElementStatus('codeMessage', 'Code request failed (network error)', 'err');
    }
  });
}

if (codeCancel) codeCancel.addEventListener('click', closeCodeDialog);

if (codeConfirm && codeInput) {
  codeConfirm.addEventListener('click', async () => {
    if (!activeCodeConfirm || !/^\d{4}$/.test(codeInput.value)) return;
    const code = codeInput.value;
    codeConfirm.disabled = true;
    try {
      await activeCodeConfirm(code);
      closeCodeDialog();
    } catch (e) {
      setElementStatus('codeMessage', e.message || 'Request failed', 'err');
      codeInput.value = '';
      codeConfirm.disabled = true;
      codeInput.focus();
    }
  });
}

const powerShutdown = document.getElementById('powerShutdown');
const powerRestart = document.getElementById('powerRestart');

function requestPower(action) {
  const title = action === 'shutdown' ? 'Shut down the frame' : 'Restart the frame';
  openCodeDialog(action, title, async (code) => {
    const response = await fetch('/api/power', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, code })
    });
    if (!response.ok) {
      throw new Error(await responseDetail(response, `Power request failed (${response.status})`));
    }

    setElementStatus('powerStatus', action === 'shutdown' ? 'Shutting down...' : 'Restarting...', 'ok');
    if (powerShutdown) powerShutdown.disabled = true;
    if (powerRestart) powerRestart.disabled = true;
  });
}

if (powerShutdown) powerShutdown.addEventListener('click', () => requestPower('shutdown'));
if (powerRestart) powerRestart.addEventListener('click', () => requestPower('restart'));

function showSection(name) {
  const section = document.getElementById('section-' + name);
  if (!section) return;

  document.querySelectorAll('.section').forEach((item) => {
    item.classList.toggle('is-active', item === section);
  });
  document.querySelectorAll('.menu-item').forEach((button) => {
    const active = button.getAttribute('data-section') === name;
    button.classList.toggle('is-active', active);
    if (active) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  history.replaceState(null, '', '#' + name);

  if (name === 'photos') refreshGallery();
  if (name === 'layout') loadSettings();
}

document.querySelectorAll('.menu-item').forEach((button) => {
  button.addEventListener('click', () => showSection(button.getAttribute('data-section')));
});

function sectionFromHash() {
  const name = location.hash.slice(1);
  if (name === 'photos' || name === 'layout' || name === 'upload') return name;
  return 'upload';
}

const initialSection = sectionFromHash();
showSection(initialSection);
if (initialSection !== 'layout') loadSettings();
window.addEventListener('hashchange', () => showSection(sectionFromHash()));
