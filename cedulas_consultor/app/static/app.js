/**
 * Frontend de Cédulas Consultor.
 * Vanilla JS, sin frameworks. Comunicación con el backend via REST + WebSocket.
 */

const API = {
  upload: (formData) => fetch('/api/files/upload', { method: 'POST', body: formData }),
  getJob: (jobId) => fetch(`/api/jobs/${jobId}`).then(r => r.json()),
  getRecords: (jobId, status = '', limit = 50, offset = 0) =>
    fetch(`/api/jobs/${jobId}/records?status=${status}&limit=${limit}&offset=${offset}`).then(r => r.json()),
  startSession: (jobId, operatorId) => fetch('/api/jobs/sessions/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ job_id: jobId, operator_id: operatorId || null }),
  }).then(r => r.json()),
  pauseSession: (opId) => fetch(`/api/jobs/sessions/${opId}/pause`, { method: 'POST' }).then(r => r.json()),
  resumeSession: (opId) => fetch(`/api/jobs/sessions/${opId}/resume`, { method: 'POST' }).then(r => r.json()),
  stopSession: (opId) => fetch(`/api/jobs/sessions/${opId}/stop`, { method: 'POST' }).then(r => r.json()),
  captchaResolved: (opId) => fetch(`/api/jobs/sessions/${opId}/captcha-resolved`, { method: 'POST' }).then(r => r.json()),
  retryErrors: (jobId) => fetch('/api/jobs/retry-errors', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ job_id: jobId }),
  }).then(r => r.json()),
};

// Estado global de la UI
const state = {
  jobId: null,
  currentFile: null,
  currentPage: 0,
  pageSize: 50,
  filterStatus: '',
  captchaPendingOperator: null,
  operators: {},  // operatorId -> { status, cedula }
  ws: null,
};

// --- DOM refs ---
const $ = id => document.getElementById(id);

const uploadSection = $('upload-section');
const jobSection = $('job-section');
const queueSection = $('queue-section');
const uploadForm = $('upload-form');
const fileInput = $('file-input');
const uploadArea = $('upload-area');
const uploadFeedback = $('upload-feedback');
const uploadBtn = $('upload-btn');
const startBtn = $('start-btn');
const operatorIdInput = $('operator-id-input');
const captchaAlert = $('captcha-alert');
const captchaDoneBtn = $('captcha-done-btn');
const captchaMsg = $('captcha-msg');
const retryBtn = $('retry-btn');
const operatorsList = $('operators-list');
const recordsTbody = $('records-tbody');
const filterStatus = $('filter-status');
const prevPageBtn = $('prev-page-btn');
const nextPageBtn = $('next-page-btn');
const pageInfo = $('page-info');
const eventLog = $('event-log');
const wsStatus = $('ws-status');
const progressBar = $('progress-bar');

// --- WebSocket ---
function connectWebSocket() {
  const wsUrl = `ws://${window.location.host}/ws`;
  state.ws = new WebSocket(wsUrl);

  state.ws.onopen = () => {
    wsStatus.textContent = 'Conectado';
    wsStatus.classList.add('connected');
    logEvent('Conexión WebSocket establecida', 'info');
  };

  state.ws.onclose = () => {
    wsStatus.textContent = 'Desconectado';
    wsStatus.classList.remove('connected');
    logEvent('WebSocket desconectado. Reconectando en 3s...', 'error');
    setTimeout(connectWebSocket, 3000);
  };

  state.ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      handleServerEvent(data);
    } catch (e) {
      console.error('Error parsing WS message:', e);
    }
  };
}

function handleServerEvent(data) {
  const { event } = data;

  switch (event) {
    case 'record_updated':
      logEvent(`[${data.cedula}] En proceso (intento ${data.attempt})`, 'info');
      updateOperatorCard(data.operator_id || 'unknown', { cedula: data.cedula, status: 'processing' });
      refreshStats();
      break;

    case 'captcha_required':
      state.captchaPendingOperator = data.operator_id;
      captchaMsg.textContent = `Operador ${data.operator_id} necesita CAPTCHA para cédula ${data.cedula}`;
      captchaAlert.classList.remove('hidden');
      logEvent(`[${data.cedula}] CAPTCHA requerido — resuelve en el navegador`, 'captcha');
      updateOperatorCard(data.operator_id, { cedula: data.cedula, status: 'captcha_pending' });
      break;

    case 'record_done':
      captchaAlert.classList.add('hidden');
      logEvent(`[${data.cedula}] Consultado ✓ — ${data.puesto_votacion || 'sin datos de puesto'}`, 'done');
      updateRecordRow(data.record_id, data);
      refreshStats();
      break;

    case 'record_error':
      logEvent(`[${data.cedula}] Error: ${data.error}`, 'error');
      updateRecordRow(data.record_id, data);
      refreshStats();
      break;

    case 'job_completed':
      logEvent(`Job completado. Total procesados: ${Object.values(data.counts).reduce((a, b) => a + b, 0)}`, 'done');
      refreshStats();
      break;

    default:
      logEvent(`Evento: ${event}`, 'info');
  }
}

// --- Upload ---
fileInput.addEventListener('change', (e) => {
  const file = e.target.files[0];
  if (file) {
    state.currentFile = file;
    uploadBtn.disabled = false;
    showFeedback(`Archivo seleccionado: ${file.name} (${(file.size / 1024).toFixed(1)} KB)`, 'info');
    uploadBtn.disabled = false;
  }
});

uploadArea.addEventListener('dragover', (e) => {
  e.preventDefault();
  uploadArea.classList.add('drag-over');
});

uploadArea.addEventListener('dragleave', () => uploadArea.classList.remove('drag-over'));

uploadArea.addEventListener('drop', (e) => {
  e.preventDefault();
  uploadArea.classList.remove('drag-over');
  const file = e.dataTransfer.files[0];
  if (file) {
    state.currentFile = file;
    uploadBtn.disabled = false;
    showFeedback(`Archivo listo: ${file.name}`, 'info');
  }
});

uploadForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!state.currentFile) return;

  uploadBtn.disabled = true;
  uploadBtn.textContent = 'Cargando...';

  const formData = new FormData();
  formData.append('file', state.currentFile);

  try {
    const resp = await API.upload(formData);
    const data = await resp.json();

    if (!resp.ok) {
      const msg = data.detail?.message || data.detail || 'Error desconocido';
      const errs = data.detail?.errors || [];
      showFeedback(`Error: ${msg}\n${errs.join('\n')}`, 'error');
      return;
    }

    state.jobId = data.job_id;
    const s = data.statistics;
    const warnings = data.warnings || [];

    let msg = `Cargado exitosamente: ${s.valid} cédulas válidas.`;
    if (s.invalid > 0) msg += ` ${s.invalid} inválidas.`;
    if (s.duplicates_removed > 0) msg += ` ${s.duplicates_removed} duplicadas eliminadas.`;

    showFeedback(msg, warnings.length > 0 ? 'warning' : 'success');
    if (warnings.length > 0) {
      const warnDiv = document.createElement('ul');
      warnings.forEach(w => {
        const li = document.createElement('li');
        li.textContent = w;
        warnDiv.appendChild(li);
      });
      uploadFeedback.appendChild(warnDiv);
    }

    // Actualizar botones de exportación
    $('export-excel-btn').href = `/api/export/${state.jobId}/excel`;
    $('export-csv-btn').href = `/api/export/${state.jobId}/csv`;

    // Mostrar secciones
    jobSection.classList.remove('hidden');
    queueSection.classList.remove('hidden');

    // Actualizar stats y tabla
    await refreshStats();
    await loadRecordsPage(0);

    logEvent(`Job creado: ${data.job_name} (${s.valid} cédulas válidas)`, 'info');

  } catch (err) {
    showFeedback(`Error de red: ${err.message}`, 'error');
  } finally {
    uploadBtn.disabled = false;
    uploadBtn.textContent = 'Cargar y validar';
  }
});

// --- Operadores ---
startBtn.addEventListener('click', async () => {
  if (!state.jobId) return;
  const opId = operatorIdInput.value.trim() || null;

  try {
    const data = await API.startSession(state.jobId, opId);
    if (data.operator_id) {
      createOperatorCard(data.operator_id);
      logEvent(`Operador ${data.operator_id} iniciado`, 'info');
    }
  } catch (err) {
    logEvent(`Error iniciando sesión: ${err.message}`, 'error');
  }
});

function createOperatorCard(opId) {
  state.operators[opId] = { status: 'active', cedula: null };

  const card = document.createElement('div');
  card.className = 'operator-card';
  card.id = `op-${opId}`;
  card.innerHTML = `
    <span class="op-id">${opId}</span>
    <span class="op-status">Iniciando...</span>
    <span class="op-cedula"></span>
    <button class="btn btn-secondary btn-sm" onclick="pauseOperator('${opId}')">Pausar</button>
    <button class="btn btn-danger btn-sm" onclick="stopOperator('${opId}')">Detener</button>
  `;
  operatorsList.appendChild(card);
}

function updateOperatorCard(opId, updates) {
  const card = $(`op-${opId}`);
  if (!card) return;
  if (updates.cedula) card.querySelector('.op-cedula').textContent = `CC: ${updates.cedula}`;
  if (updates.status) {
    const statusMap = {
      processing: 'Procesando...',
      captcha_pending: '⚠ CAPTCHA pendiente',
      paused: 'Pausado',
      active: 'Activo',
    };
    card.querySelector('.op-status').textContent = statusMap[updates.status] || updates.status;
  }
}

window.pauseOperator = async (opId) => {
  await API.pauseSession(opId);
  updateOperatorCard(opId, { status: 'paused' });
};

window.stopOperator = async (opId) => {
  await API.stopSession(opId);
  const card = $(`op-${opId}`);
  if (card) card.remove();
  delete state.operators[opId];
};

// --- CAPTCHA ---
captchaDoneBtn.addEventListener('click', async () => {
  if (!state.captchaPendingOperator) return;
  await API.captchaResolved(state.captchaPendingOperator);
  captchaAlert.classList.add('hidden');
  state.captchaPendingOperator = null;
  logEvent('Señal de CAPTCHA resuelto enviada', 'info');
});

// --- Retry errors ---
retryBtn.addEventListener('click', async () => {
  if (!state.jobId) return;
  const data = await API.retryErrors(state.jobId);
  logEvent(`${data.marked_for_retry} registros marcados para reintento`, 'info');
  await refreshStats();
  await loadRecordsPage(0);
});

// --- Stats ---
async function refreshStats() {
  if (!state.jobId) return;
  const data = await API.getJob(state.jobId);
  const counts = data.counts || {};
  const job = data.job || {};

  $('stat-total').textContent = job.total || 0;
  $('stat-done').textContent = counts.done || 0;
  $('stat-error').textContent = counts.error || 0;
  $('stat-pending').textContent = (counts.pending || 0) + (counts.retry || 0);
  $('stat-captcha').textContent = counts.captcha_pending || 0;

  const total = job.total || 1;
  const done = (counts.done || 0) + (counts.error || 0) + (counts.invalid || 0);
  const pct = Math.round((done / total) * 100);
  progressBar.style.width = `${pct}%`;
}

// --- Tabla de records ---
filterStatus.addEventListener('change', () => {
  state.filterStatus = filterStatus.value;
  loadRecordsPage(0);
});

$('refresh-table-btn').addEventListener('click', () => loadRecordsPage(state.currentPage));
prevPageBtn.addEventListener('click', () => loadRecordsPage(state.currentPage - 1));
nextPageBtn.addEventListener('click', () => loadRecordsPage(state.currentPage + 1));

async function loadRecordsPage(page) {
  if (!state.jobId) return;
  state.currentPage = Math.max(0, page);
  const offset = state.currentPage * state.pageSize;

  const data = await API.getRecords(state.jobId, state.filterStatus, state.pageSize, offset);
  const records = data.records || [];

  renderRecordsTable(records);

  pageInfo.textContent = `Página ${state.currentPage + 1}`;
  prevPageBtn.disabled = state.currentPage === 0;
  nextPageBtn.disabled = records.length < state.pageSize;
}

function renderRecordsTable(records) {
  recordsTbody.innerHTML = '';
  records.forEach(r => {
    const tr = document.createElement('tr');
    tr.id = `row-${r.id}`;
    tr.innerHTML = `
      <td title="${r.cedula}">${r.cedula}</td>
      <td><span class="status-badge status-${r.status}">${statusLabel(r.status)}</span></td>
      <td title="${r.puesto_votacion || ''}">${r.puesto_votacion || '—'}</td>
      <td style="text-align:center">${r.mesa || '—'}</td>
      <td style="text-align:center">${r.zona || '—'}</td>
      <td>${r.departamento || '—'}</td>
      <td>${r.municipio || '—'}</td>
      <td title="${r.localidad || ''}">${r.localidad || '—'}</td>
      <td title="${r.direccion || ''}">${r.direccion ? r.direccion.substring(0,25)+'...' : '—'}</td>
      <td style="text-align:center">${r.attempt}</td>
      <td>${r.consulted_at ? new Date(r.consulted_at).toLocaleString('es-CO') : '—'}</td>
      <td title="${r.mensaje_error || ''}">${r.mensaje_error ? r.mensaje_error.substring(0, 40) + '...' : '—'}</td>
    `;
    recordsTbody.appendChild(tr);
  });
}

function updateRecordRow(recordId, data) {
  // Actualización parcial de una fila existente vía evento WS
  // En lugar de manipular celdas individuales, se recarga la página actual
  // para mantener consistencia. Para UX en tiempo real se podría optimizar.
  loadRecordsPage(state.currentPage);
}

function statusLabel(status) {
  const labels = {
    pending: 'Pendiente',
    processing: 'En proceso',
    captcha_pending: 'CAPTCHA',
    done: 'Consultado',
    error: 'Error',
    retry: 'Reintento',
    invalid: 'Inválido',
  };
  return labels[status] || status;
}

// --- Event log ---
function logEvent(message, type = 'info') {
  const entry = document.createElement('div');
  entry.className = `entry ${type}`;
  const time = new Date().toLocaleTimeString('es-CO');
  entry.textContent = `[${time}] ${message}`;
  eventLog.insertBefore(entry, eventLog.firstChild);

  // Mantener máximo 100 entradas
  while (eventLog.children.length > 100) {
    eventLog.removeChild(eventLog.lastChild);
  }
}

// --- Feedback de upload ---
function showFeedback(message, type) {
  uploadFeedback.textContent = message;
  uploadFeedback.className = type;
  uploadFeedback.classList.remove('hidden');
}

// --- Inicialización ---
connectWebSocket();
logEvent('Aplicación iniciada', 'info');
