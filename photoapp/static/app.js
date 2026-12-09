const MAX_FILES = 20;
const MAX_TOTAL_BYTES = 500 * 1024 * 1024;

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

let objectUrls = [];

function setStatus(msg, cls) {
  status.textContent = msg;
  status.className = 'status' + (cls ? ' ' + cls : '');
}

function setProgress(pct) {
  progressFill.style.width = pct + '%';
  progressText.textContent = pct + '%';
}

function resetSelection() {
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

function upload() {
  const files = picker.files;
  if (!files || !files.length) return;

  btn.disabled = true;
  btn.textContent = 'Uploading...';
  progressWrap.classList.remove('hidden');
  setProgress(0);
  setStatus('');

  const fd = new FormData();
  for (const f of files) fd.append('files', f);

  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/upload');

  xhr.upload.addEventListener('progress', (e) => {
    if (e.lengthComputable) {
      setProgress(Math.round(e.loaded / e.total * 100));
    }
  });

  xhr.addEventListener('load', () => {
    progressWrap.classList.add('hidden');
    let body = null;
    try { body = JSON.parse(xhr.responseText); } catch {}

    if (xhr.status >= 200 && xhr.status < 300) {
      const count = body && body.count ? body.count : files.length;
      setStatus(`Uploaded ${count} photo${count > 1 ? 's' : ''}!`, 'ok');
      resetSelection();
      refreshGallery();
    } else {
      const detail = body && body.detail ? body.detail : `Upload failed (${xhr.status})`;
      setStatus(detail, 'err');
      btn.textContent = 'Try again';
      btn.disabled = false;
    }
  });

  xhr.addEventListener('error', () => {
    progressWrap.classList.add('hidden');
    setStatus('Network error', 'err');
    btn.textContent = 'Try again';
    btn.disabled = false;
  });

  xhr.send(fd);
}

async function refreshGallery() {
  try {
    const r = await fetch('/uploads?limit=40', { cache: 'no-store' });
    if (!r.ok) return;
    const data = await r.json();
    const items = data.uploads || [];

    gallery.innerHTML = '';
    if (!items.length) {
      const empty = document.createElement('p');
      empty.className = 'empty';
      empty.textContent = 'No uploads yet.';
      gallery.appendChild(empty);
      return;
    }
    for (const u of items) {
      const img = document.createElement('img');
      img.src = u.url;
      img.alt = u.filename;
      img.loading = 'lazy';
      gallery.appendChild(img);
    }
  } catch (e) {
    console.error('Gallery refresh failed', e);
  }
}

refreshGallery();
setInterval(refreshGallery, 5000);
