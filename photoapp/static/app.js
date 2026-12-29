const MAX_FILES = 20;
const MAX_FILE_BYTES = 48 * 1024 * 1024;
const MAX_TOTAL_BYTES = 500 * 1024 * 1024;
const GALLERY_PAGE_SIZE = 40;
const UPLOAD_TRANSFER_IDLE_MS = 25000;
// Keep this above app.py's HEIF_CONVERT_TIMEOUT_SECONDS (180 s).
const UPLOAD_RESPONSE_GRACE_MS = 200000;
const searchParams = new URLSearchParams(location.search);
const diagnosticsMode = searchParams.get('diag') === '1';
const uploadTimeoutParam = diagnosticsMode
  ? Number(searchParams.get('diag_timeout'))
  : NaN;
const transferIdleTimeoutMs = Number.isFinite(uploadTimeoutParam) && uploadTimeoutParam > 0
  ? uploadTimeoutParam
  : UPLOAD_TRANSFER_IDLE_MS;
const uploadIdsByFile = new WeakMap();

function newUploadId() {
  if (window.crypto && typeof window.crypto.randomUUID === 'function') {
    return window.crypto.randomUUID();
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, character => {
    const random = Math.floor(Math.random() * 16);
    return (character === 'x' ? random : (random & 0x3) | 0x8).toString(16);
  });
}

function uploadIdFor(file) {
  let id = uploadIdsByFile.get(file);
  if (!id) {
    id = newUploadId();
    uploadIdsByFile.set(file, id);
  }
  return id;
}

function bindUploadTimeout(xhr, onTimeout) {
  const controller = new AbortController();
  let timedOut = false;
  let timer = null;
  let expiredBudget = null;
  const abortRequest = () => xhr.abort();
  controller.signal.addEventListener('abort', abortRequest, { once: true });
  const arm = (phase, delay) => {
    clearTimeout(timer);
    expiredBudget = { phase, delay };
    timer = setTimeout(() => {
      timedOut = true;
      onTimeout(timeoutMessage());
      controller.abort();
    }, delay);
  };
  const timeoutMessage = () => {
    const phase = expiredBudget && expiredBudget.phase;
    const delay = expiredBudget && expiredBudget.delay;
    return `${phase === 'response' ? 'Server response' : 'Transfer idle'} timeout after ${delay} ms`;
  };
  return {
    didTimeout: () => timedOut,
    message: timeoutMessage,
    start: () => arm('transfer', transferIdleTimeoutMs),
    noteProgress: event => {
      if (event.total > 0 && event.loaded >= event.total) {
        arm('response', UPLOAD_RESPONSE_GRACE_MS);
      } else {
        arm('transfer', transferIdleTimeoutMs);
      }
    },
    clear: () => {
      clearTimeout(timer);
      controller.signal.removeEventListener('abort', abortRequest);
    }
  };
}

function logUploadTimeout(fileName, message) {
  console.info(`${fileName}: ${message}; request was aborted.`);
}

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
let selectedFiles = [];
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
  selectedFiles = [];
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
  const files = Array.from(picker.files || []);
  picker.value = '';
  if (diagnosticsMode) recordSelectionDiagnostic(files);

  objectUrls.forEach(u => URL.revokeObjectURL(u));
  objectUrls = [];
  preview.innerHTML = '';
  retryQueue = null;
  selectedFiles = [];
  setStatus('');

  if (files.length === 0) {
    pickerHint.textContent = 'The picker returned no files. Try selecting individual photos rather than an album.';
    pickerHint.classList.add('err');
    previewSection.classList.add('hidden');
    btn.disabled = true;
    return;
  }

  const zeroByteFiles = files.filter(file => file.size === 0);
  const validFiles = files.filter(file => file.size > 0);
  const heicFiles = validFiles.filter(isHeicFile);
  const jpegFiles = validFiles.filter(isJpegFile);
  const otherTypeCount = validFiles.length - heicFiles.length - jpegFiles.length;
  const totalBytes = validFiles.reduce((sum, file) => sum + file.size, 0);
  const nonJpegSummary = `${jpegFiles.length} JPEG, ${heicFiles.length} HEIC/HEIF (converted by the frame), ${otherTypeCount} other types`;
  const skippedSummary = `${zeroByteFiles.length} skipped`;
  const zeroByteMessage = zeroByteFiles.length
    ? `${zeroByteFiles.map(file => file.name).join(', ')} could not be read (size 0), most likely because they are not downloaded from iCloud yet. Opening them in Photos first may fix it.`
    : '';

  if (validFiles.length === 0) {
    pickerHint.textContent = `Everything was rejected: no usable files were selected, so no upload was started. ${zeroByteMessage}`;
    pickerHint.classList.add('err');
    previewSection.classList.add('hidden');
    btn.disabled = true;
    return;
  }

  if (validFiles.length > MAX_FILES) {
    pickerHint.textContent = `Too many! Select up to ${MAX_FILES} photos. ${nonJpegSummary}, ${skippedSummary}.${zeroByteMessage ? ` ${zeroByteMessage}` : ''}`;
    pickerHint.classList.add('err');
    previewSection.classList.add('hidden');
    btn.disabled = true;
    return;
  }

  const oversizedFiles = validFiles.filter(file => file.size > MAX_FILE_BYTES);
  if (oversizedFiles.length) {
    const names = oversizedFiles.map(file => file.name).join(', ');
    pickerHint.textContent = `${names} exceed the 48 MB per-photo limit. Choose smaller files. ${nonJpegSummary}, ${skippedSummary}.${zeroByteMessage ? ` ${zeroByteMessage}` : ''}`;
    pickerHint.classList.add('err');
    previewSection.classList.add('hidden');
    btn.disabled = true;
    return;
  }

  if (totalBytes > MAX_TOTAL_BYTES) {
    const selectedMB = Math.ceil(totalBytes / (1024 * 1024));
    pickerHint.textContent = `Selected photos total ${selectedMB} MB. The limit is 500 MB; choose fewer photos. ${nonJpegSummary}, ${skippedSummary}.${zeroByteMessage ? ` ${zeroByteMessage}` : ''}`;
    pickerHint.classList.add('err');
    previewSection.classList.add('hidden');
    btn.disabled = true;
    return;
  }

  selectedFiles = validFiles;
  const selectedMB = Math.max(1, Math.ceil(totalBytes / (1024 * 1024)));
  pickerHint.textContent = `Selected ${validFiles.length} photo${validFiles.length > 1 ? 's' : ''} (${selectedMB} MB): ${nonJpegSummary}, ${skippedSummary}`;
  pickerHint.classList.remove('err');
  previewSection.classList.remove('hidden');
  btn.disabled = false;
  btn.textContent = 'Upload';
  if (zeroByteMessage) setStatus(zeroByteMessage, 'err');
  progressWrap.classList.add('hidden');

  for (const f of validFiles) {
    const url = URL.createObjectURL(f);
    objectUrls.push(url);
    const img = document.createElement('img');
    img.src = url;
    img.alt = f.name;
    preview.appendChild(img);
  }
});

function isJpegFile(file) {
  return file.type.toLowerCase() === 'image/jpeg' || /\.jpe?g$/i.test(file.name);
}

function isHeicFile(file) {
  return /^image\/hei[cf]$/.test(file.type.toLowerCase()) || /\.hei[cf]$/i.test(file.name);
}

/* BEGIN SELECTION DIAGNOSTICS: keep the five most recent picker snapshots for inspection. */
function recordSelectionDiagnostic(files) {
  const selection = {
    at: new Date().toISOString(),
    count: files.length,
    totalBytes: files.reduce((sum, file) => sum + file.size, 0),
    entries: files.map(file => ({
      name: file.name,
      size: file.size,
      type: file.type,
      lastModified: file.lastModified
    }))
  };

  try {
    let previous = [];
    try {
      const stored = JSON.parse(localStorage.getItem('selectionDiag') || '[]');
      if (Array.isArray(stored)) previous = stored;
    } catch (error) {}
    localStorage.setItem('selectionDiag', JSON.stringify([...previous, selection].slice(-5)));
  } catch (error) {}
}
/* END SELECTION DIAGNOSTICS */

btn.addEventListener('click', upload);

function postOne(file, onUploaded) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const timeout = bindUploadTimeout(xhr, message => logUploadTimeout(file.name, message));
    let settled = false;
    const finish = (handler, value, retryable = false) => {
      if (settled) return;
      settled = true;
      timeout.clear();
      if (handler === 'resolve') resolve(value);
      else {
        value.retryable = retryable;
        reject(value);
      }
    };
    xhr.open('POST', '/upload');
    xhr.setRequestHeader('X-Upload-Id', uploadIdFor(file));

    // Safari on iOS fires few or no upload-progress events for one large
    // multipart body, so progress is driven per file: bytes of finished files
    // plus whatever this file reports.
    xhr.upload.addEventListener('progress', (e) => {
      timeout.noteProgress(e);
      if (e.lengthComputable) onUploaded(e.loaded);
    });

    xhr.addEventListener('load', () => {
      let body = null;
      try { body = JSON.parse(xhr.responseText); } catch {}
      if (xhr.status >= 200 && xhr.status < 300) {
        finish('resolve', body);
      } else {
        finish(
          'reject',
          new Error(body && body.detail ? body.detail : `Upload failed (${xhr.status})`),
          xhr.status >= 500 && xhr.status <= 599
        );
      }
    });
    xhr.addEventListener('error', () => finish('reject', new Error('Network error'), true));
    xhr.addEventListener('abort', () => {
      if (timeout.didTimeout()) {
        finish('reject', new Error(timeout.message()), true);
      } else {
        finish('reject', new Error('Request aborted'));
      }
    });

    const fd = new FormData();
    fd.append('files', file);
    timeout.start();
    xhr.send(fd);
  });
}

async function upload() {
  if (new URLSearchParams(location.search).get('diag') === '1') {
    return diagnosticsUpload();
  }

  const files = retryQueue || selectedFiles;
  if (!files.length) return;

  const totalBytes = files.reduce((sum, f) => sum + f.size, 0) || 1;
  let doneBytes = 0;
  let uploaded = 0;
  let attempted = 0;
  let retried = 0;
  const retriedNames = [];
  const failedFiles = [];
  const failedFileObjects = new Set();
  let highestProgress = 0;
  const showProgress = percent => {
    highestProgress = Math.max(highestProgress, Math.min(100, percent));
    setProgress(highestProgress);
  };

  btn.disabled = true;
  progressWrap.classList.remove('hidden');
  setProgress(0);
  setStatus('');

  for (let i = 0; i < files.length; i++) {
    const file = files[i];
    btn.textContent = files.length > 1 ? `Uploading ${i + 1} of ${files.length}...` : 'Uploading...';
    showProgress(Math.round(doneBytes / totalBytes * 100));

    attempted += 1;
    let savedThisFile = false;
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        await postOne(file, (loaded) => {
          const sent = doneBytes + Math.min(loaded, file.size);
          showProgress(Math.min(99, Math.round(sent / totalBytes * 100)));
        });
        savedThisFile = true;
        if (attempt === 1) {
          retried += 1;
          retriedNames.push(`${file.name}: retried and saved`);
        }
        break;
      } catch (err) {
        if (attempt === 0 && err.retryable) continue;
        failedFiles.push(`${file.name}: ${attempt === 1 ? 'failed twice' : 'failed'} (${err.message})`);
        failedFileObjects.add(file);
        break;
      }
    }

    if (savedThisFile) {
      uploaded += 1;
      doneBytes += file.size;
    }
    showProgress(Math.round(doneBytes / totalBytes * 100));
  }

  progressWrap.classList.add('hidden');
  const summary = `Attempted ${attempted}, saved ${uploaded}, retried ${retried}, failed ${failedFiles.length}.`;
  const details = [...retriedNames, ...failedFiles].join(' ');
  if (failedFiles.length) {
    setStatus(`${details} ${summary}`, 'err');
    retryQueue = files.filter(file => failedFileObjects.has(file));
    btn.textContent = 'Retry failed files';
    btn.disabled = false;
    if (uploaded) refreshGallery();
  } else {
    setStatus(`Uploaded ${uploaded} photo${uploaded > 1 ? 's' : ''}!${details ? ` ${details}` : ''} ${summary}`, 'ok');
    resetSelection();
    refreshGallery();
  }
}

/* BEGIN UPLOAD DIAGNOSTICS: remove this block to remove the opt-in client report. */
const diagnosticsContainer = document.getElementById('diagnosticsContainer');
const diagnosticsTransferTimeoutMs = transferIdleTimeoutMs;
let diagnosticsBatch = null;
let diagnosticsBusy = false;
let diagnosticsElapsedTimer = null;
let diagnosticsReportParts = null;
let diagnosticsLastPersistAt = 0;

if (diagnosticsMode && diagnosticsContainer) {
  diagnosticsContainer.hidden = false;
  diagnosticsContainer.style.cssText = 'margin-top:16px; padding-top:12px; border-top:1px solid #8886';
  diagnosticsContainer.innerHTML = `
    <h2>Upload diagnostics</h2>
    <p class="hint">Transfer idle timeout: ${diagnosticsTransferTimeoutMs} ms. Server response grace: ${UPLOAD_RESPONSE_GRACE_MS} ms.</p>
    <div style="display:flex; gap:8px; flex-wrap:wrap">
      <button id="diagnosticsSmall" type="button" class="button-secondary" disabled>Send one small file</button>
      <button id="diagnosticsProbe" type="button" class="button-secondary">Probe server</button>
    </div>
    <p id="diagnosticsSummary" class="hint" aria-live="polite">No diagnostic batch yet.</p>
    <div style="overflow-x:auto">
      <table style="width:100%; border-collapse:collapse; text-align:left; font-size:0.9em">
        <thead><tr><th>#</th><th>File</th><th>Size</th><th>Uploaded</th><th>Headers</th><th>End</th><th>Outcome</th><th>HTTP</th><th>Max %</th></tr></thead>
        <tbody id="diagnosticsRows"></tbody>
      </table>
    </div>
    <p id="diagnosticsProbeResult" class="hint"></p>
    <label for="diagnosticsJson">Full diagnostic JSON</label>
    <textarea id="diagnosticsJson" readonly rows="12" style="box-sizing:border-box; width:100%; font-family:monospace"></textarea>
  `;
  diagnosticsReportParts = {
    small: document.getElementById('diagnosticsSmall'),
    probe: document.getElementById('diagnosticsProbe'),
    summary: document.getElementById('diagnosticsSummary'),
    rows: document.getElementById('diagnosticsRows'),
    probeResult: document.getElementById('diagnosticsProbeResult'),
    json: document.getElementById('diagnosticsJson')
  };

  picker.addEventListener('change', updateDiagnosticsSmallButton);
  diagnosticsReportParts.small.addEventListener('click', () => {
    const files = selectedFiles;
    if (!files.length) return;
    const smallest = files.reduce((best, file) => file.size < best.size ? file : best);
    diagnosticsUpload([smallest], { preserveSelection: true, kind: 'single' });
  });
  diagnosticsReportParts.probe.addEventListener('click', runDiagnosticsProbe);
  updateDiagnosticsSmallButton();
}

function updateDiagnosticsSmallButton() {
  if (!diagnosticsReportParts) return;
  diagnosticsReportParts.small.disabled = diagnosticsBusy || !selectedFiles.length;
  diagnosticsReportParts.probe.disabled = diagnosticsBusy;
}

function diagnosticsConnectionSnapshot() {
  const connection = navigator.connection;
  return {
    effectiveType: connection && connection.effectiveType != null ? connection.effectiveType : null,
    rtt: connection && connection.rtt != null ? connection.rtt : null,
    downlink: connection && connection.downlink != null ? connection.downlink : null,
    saveData: connection && connection.saveData != null ? connection.saveData : null
  };
}

function newDiagnosticsBatch(kind = 'batch') {
  const batch = {
    kind,
    runId: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
    startedAt: new Date().toISOString(),
    startedPerf: performance.now(),
    userAgent: navigator.userAgent,
    connection: diagnosticsConnectionSnapshot(),
    records: [],
    events: [],
    probe: null
  };
  diagnosticsBatch = batch;
  return batch;
}

function diagnosticElapsed(batch) {
  return Math.max(0, (performance.now() - batch.startedPerf) / 1000);
}

function diagnosticsSummary(batch) {
  const attempted = batch.records.length;
  const saved = batch.records.filter(record => record.outcome === 'ok').length;
  const retried = batch.records.filter(record => record.retried).length;
  const failed = batch.records.filter(record => record.outcome === 'failed_twice' || record.outcome === 'error' || record.outcome === 'timeout').length;
  const firstFailure = batch.records.find(record => record.outcome && record.outcome !== 'ok');
  const pending = batch.records.some(record => !record.outcome);
  const outcome = firstFailure ? firstFailure.outcome : (pending || !attempted ? 'pending' : 'ok');
  const failureText = firstFailure ? `file ${firstFailure.index}` : 'none';
  return `attempted ${attempted}, saved ${saved}, retried ${retried}, failed ${failed}, first failure at ${failureText}, outcome ${outcome}, elapsed ${diagnosticElapsed(batch).toFixed(1)}s`;
}

function diagnosticsJsonObject(batch) {
  return {
    kind: batch.kind,
    runId: batch.runId,
    startedAt: batch.startedAt,
    userAgent: batch.userAgent,
    connection: batch.connection,
    summary: diagnosticsSummary(batch),
    records: batch.records,
    events: batch.events,
    probe: batch.probe
  };
}

function diagnosticsPersistReport(batch) {
  try {
    let previous = [];
    try {
      const stored = JSON.parse(localStorage.getItem('uploadDiagRuns') || '[]');
      if (Array.isArray(stored)) previous = stored;
    } catch (error) {}
    if (!previous.length) {
      try {
        const stored = JSON.parse(localStorage.getItem('uploadDiag') || 'null');
        if (stored && typeof stored === 'object') {
          previous = [{ ...stored, kind: stored.kind || 'batch', runId: stored.runId || `legacy-${stored.startedAt || Date.now()}` }];
        }
      } catch (error) {}
    }
    const current = diagnosticsJsonObject(batch);
    const runs = [current, ...previous.filter(run => run.runId !== batch.runId)].slice(0, 3);
    localStorage.setItem('uploadDiagRuns', JSON.stringify(runs));
    localStorage.setItem('uploadDiag', JSON.stringify(runs[0]));
  } catch (error) {}
  diagnosticsLastPersistAt = Date.now();
}

function diagnosticsRefreshReport(options = {}) {
  if (!diagnosticsBatch || !diagnosticsReportParts) return;
  const batch = diagnosticsBatch;
  diagnosticsReportParts.summary.textContent = diagnosticsSummary(batch);
  diagnosticsReportParts.rows.textContent = '';
  for (const record of batch.records) {
    const row = document.createElement('tr');
    const values = [
      record.index,
      record.name,
      `${record.size} bytes`,
      record.t_uploaded_ms == null ? '—' : `${record.t_uploaded_ms} ms`,
      record.t_headers_ms == null ? '—' : `${record.t_headers_ms} ms`,
      record.t_end_ms == null ? 'pending' : `${record.t_end_ms} ms`,
      record.outcome || 'pending',
      record.http_status == null ? '—' : record.http_status,
      `${record.max_upload_percent_seen}%`
    ];
    for (const value of values) {
      const cell = document.createElement('td');
      cell.textContent = String(value);
      cell.style.padding = '4px';
      row.appendChild(cell);
    }
    diagnosticsReportParts.rows.appendChild(row);
  }
  diagnosticsReportParts.probeResult.textContent = batch.probe
    ? `Probe: ${batch.probe.outcome || 'pending'}; HTTP ${batch.probe.http_status == null ? '—' : batch.probe.http_status}; headers ${batch.probe.t_headers_ms == null ? '—' : batch.probe.t_headers_ms + ' ms'}; end ${batch.probe.t_end_ms == null ? 'pending' : batch.probe.t_end_ms + ' ms'}`
    : '';
  const json = JSON.stringify(diagnosticsJsonObject(batch), null, 2);
  diagnosticsReportParts.json.value = json;
  if (options.forcePersist || Date.now() - diagnosticsLastPersistAt >= 1000) {
    diagnosticsPersistReport(batch);
  }
}

function diagnosticsListenForConnectivity(batch) {
  const addEvent = (name, value) => {
    batch.events.push({ timestamp: new Date().toISOString(), event: name, value });
    diagnosticsRefreshReport({ forcePersist: true });
  };
  const onOnline = () => addEvent('online', navigator.onLine);
  const onOffline = () => addEvent('offline', navigator.onLine);
  const onVisibility = () => addEvent('visibilitychange', document.visibilityState);
  window.addEventListener('online', onOnline);
  window.addEventListener('offline', onOffline);
  document.addEventListener('visibilitychange', onVisibility);
  return () => {
    window.removeEventListener('online', onOnline);
    window.removeEventListener('offline', onOffline);
    document.removeEventListener('visibilitychange', onVisibility);
  };
}

function diagnosticTimingRecord(file, index) {
  return {
    index,
    name: file.name,
    size: file.size,
    type: file.type,
    startedAt: new Date().toISOString(),
    t_uploaded_ms: null,
    t_headers_ms: null,
    t_end_ms: null,
    outcome: null,
    http_status: null,
    error_event: null,
    error_message: null,
    max_upload_percent_seen: 0,
    online_at_start: navigator.onLine,
    online_at_end: null,
    visibility_at_start: document.visibilityState,
    visibility_at_end: null
  };
}

function diagnosticRequest(record, method, url, body, onProgress, uploadId = null) {
  return new Promise(resolve => {
    const xhr = new XMLHttpRequest();
    const startedPerf = performance.now();
    let settled = false;
    const elapsedMs = () => Math.round((performance.now() - startedPerf) * 10) / 10;
    const timeout = bindUploadTimeout(
      xhr,
      message => logUploadTimeout(record.name || 'Diagnostic probe', message)
    );
    const finish = (handler, outcome, message, retryable = false) => {
      if (settled) return;
      settled = true;
      timeout.clear();
      record.t_end_ms = elapsedMs();
      record.outcome = outcome;
      record.http_status = xhr.status || 0;
      record.error_event = handler;
      record.error_message = message || null;
      record.online_at_end = navigator.onLine;
      record.visibility_at_end = document.visibilityState;
      diagnosticsRefreshReport({ forcePersist: true });
      resolve({ ok: outcome === 'ok', body: xhr.responseText, status: xhr.status, handler, outcome, retryable });
    };

    xhr.open(method, url);
    if (uploadId) xhr.setRequestHeader('X-Upload-Id', uploadId);
    xhr.addEventListener('readystatechange', () => {
      if (xhr.readyState >= 2 && record.t_headers_ms == null) {
        record.t_headers_ms = elapsedMs();
        diagnosticsRefreshReport({ forcePersist: true });
      }
    });
    xhr.upload.addEventListener('progress', event => {
      timeout.noteProgress(event);
      if (onProgress) {
        if (!event.lengthComputable || !event.total) return;
        const percent = Math.min(100, Math.floor(event.loaded / event.total * 100));
        record.max_upload_percent_seen = Math.max(record.max_upload_percent_seen, percent);
        const uploadedTransition = event.loaded >= event.total && record.t_uploaded_ms == null;
        if (uploadedTransition) record.t_uploaded_ms = elapsedMs();
        onProgress(event.loaded, event.total);
        diagnosticsRefreshReport({ forcePersist: uploadedTransition });
      }
    });
    xhr.addEventListener('load', () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        finish('load', 'ok', null);
      } else {
        let message = `HTTP ${xhr.status}`;
        try {
          const response = JSON.parse(xhr.responseText);
          if (response && response.detail) message = response.detail;
        } catch (error) {}
        finish('load', 'error', message, xhr.status >= 500 && xhr.status <= 599);
      }
    });
    xhr.addEventListener('error', () => finish('error', 'error', 'Network error', true));
    xhr.addEventListener('abort', () => timeout.didTimeout()
      ? finish('timeout', 'timeout', timeout.message(), true)
      : finish('abort', 'abort', 'Request aborted'));
    timeout.start();
    xhr.send(body);
  });
}

async function diagnosticsUpload(requestedFiles, options = {}) {
  if (diagnosticsBusy) return;
  const files = requestedFiles || retryQueue || selectedFiles;
  if (!files.length) return;

  const batch = newDiagnosticsBatch(options.kind || 'batch');
  const stopListening = diagnosticsListenForConnectivity(batch);
  diagnosticsBusy = true;
  updateDiagnosticsSmallButton();
  if (diagnosticsReportParts) diagnosticsReportParts.probe.disabled = true;
  btn.disabled = true;
  progressWrap.classList.remove('hidden');
  setProgress(0);
  setStatus('');
  let saved = 0;
  let doneBytes = 0;
  const totalBytes = files.reduce((sum, file) => sum + file.size, 0) || 1;
  let highestProgress = 0;
  const showProgress = percent => {
    highestProgress = Math.max(highestProgress, Math.min(100, percent));
    setProgress(highestProgress);
  };
  diagnosticsElapsedTimer = setInterval(diagnosticsRefreshReport, 1000);
  diagnosticsRefreshReport({ forcePersist: true });
  const failedFileObjects = new Set();

  for (let i = 0; i < files.length; i++) {
    const file = files[i];
    const record = diagnosticTimingRecord(file, i + 1);
    record.attempts = [];
    batch.records.push(record);
    diagnosticsRefreshReport({ forcePersist: true });
    btn.textContent = files.length > 1 ? `Uploading ${i + 1} of ${files.length}...` : 'Uploading...';
    let result;
    for (let attempt = 0; attempt < 2; attempt++) {
      const attemptRecord = diagnosticTimingRecord(file, i + 1);
      record.attempts.push(attemptRecord);
      const fd = new FormData();
      fd.append('files', file);
      result = await diagnosticRequest(attemptRecord, 'POST', '/upload', fd, loaded => {
        const sent = doneBytes + Math.min(loaded, file.size);
        showProgress(Math.min(99, Math.round(sent / totalBytes * 100)));
      }, uploadIdFor(file));
      if (result.ok) {
        Object.assign(record, attemptRecord);
        record.retried = attempt === 1;
        diagnosticsRefreshReport({ forcePersist: true });
        break;
      }
      if (attempt === 0 && result.retryable) continue;
      Object.assign(record, attemptRecord);
      record.outcome = attempt === 1 ? 'failed_twice' : 'error';
      record.error_message = attempt === 1
        ? `${file.name} failed twice: ${attemptRecord.error_message}`
        : attemptRecord.error_message;
      record.retried = false;
      failedFileObjects.add(file);
      diagnosticsRefreshReport({ forcePersist: true });
      break;
    }

    if (result && result.ok) {
      saved += 1;
      doneBytes += file.size;
    }
    showProgress(Math.round(doneBytes / totalBytes * 100));
  }

  const failedRecords = batch.records.filter(record => record.outcome !== 'ok');
  const retriedRecords = batch.records.filter(record => record.retried);
  const attempted = batch.records.length;
  const summary = `Attempted ${attempted}, saved ${saved}, retried ${retriedRecords.length}, failed ${failedRecords.length}.`;
  if (attempted === files.length) {
    progressWrap.classList.add('hidden');
    const details = [
      ...retriedRecords.map(record => `${record.name}: retried and saved`),
      ...failedRecords.map(record => record.outcome === 'failed_twice'
        ? `${record.name}: failed twice`
        : `${record.name}: ${record.error_message}`)
    ].join('. ');
    setStatus(`${failedRecords.length ? details : `Uploaded ${saved} photo${saved > 1 ? 's' : ''}!${details ? ` ${details}` : ''}`} ${summary}`, failedRecords.length ? 'err' : 'ok');
    retryQueue = null;
    btn.disabled = false;
    btn.textContent = 'Upload';
    if (failedRecords.length) {
      retryQueue = files.filter(file => failedFileObjects.has(file));
      btn.textContent = 'Retry failed files';
      if (saved) refreshGallery();
    } else {
      if (!options.preserveSelection) resetSelection();
      refreshGallery();
    }
  }
  clearInterval(diagnosticsElapsedTimer);
  diagnosticsElapsedTimer = null;
  stopListening();
  diagnosticsBusy = false;
  updateDiagnosticsSmallButton();
  btn.disabled = false;
  diagnosticsRefreshReport({ forcePersist: true });
}

async function runDiagnosticsProbe() {
  if (diagnosticsBusy) return;
  const batch = diagnosticsBatch || newDiagnosticsBatch();
  const record = {
    startedAt: new Date().toISOString(),
    t_uploaded_ms: null,
    t_headers_ms: null,
    t_end_ms: null,
    outcome: null,
    http_status: null,
    error_event: null,
    error_message: null,
    online_at_start: navigator.onLine,
    online_at_end: null,
    visibility_at_start: document.visibilityState,
    visibility_at_end: null
  };
  batch.probe = record;
  diagnosticsReportParts.probe.disabled = true;
  diagnosticsRefreshReport({ forcePersist: true });
  await diagnosticRequest(record, 'GET', '/uploads?limit=1', null, null);
  diagnosticsReportParts.probe.disabled = false;
  diagnosticsRefreshReport();
}
/* END UPLOAD DIAGNOSTICS */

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
