/* ============================================================
   Memoir WebUI - application script
   Classic script (not a module) so inline onclick handlers keep
   working. All API paths stay relative and unchanged.
   ============================================================ */

'use strict';

/* ---------- theme ---------- */

function applyTheme(theme) {
  var dark = theme === 'dark';
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';

  var btn = document.getElementById('theme-toggle');
  if (!btn) return;
  btn.setAttribute('aria-label', dark ? '切换到浅色模式' : '切换到深色模式');
  var use = btn.querySelector('use');
  if (use) use.setAttribute('href', dark ? '#i-sun' : '#i-moon');
  var label = btn.querySelector('.theme-label');
  if (label) label.textContent = dark ? '浅色模式' : '深色模式';
}

function toggleTheme() {
  var current = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
  var next = current === 'dark' ? 'light' : 'dark';
  applyTheme(next);
  try {
    localStorage.setItem('memoir-theme', next);
  } catch (e) {
    /* private mode / storage disabled */
  }
}

/* ---------- mobile sidebar ---------- */

function toggleMenu(force) {
  var sidebar = document.getElementById('sidebar');
  var backdrop = document.getElementById('sidebar-backdrop');
  var btn = document.getElementById('menu-toggle');
  if (!sidebar) return;
  var open = typeof force === 'boolean' ? force : !sidebar.classList.contains('open');
  sidebar.classList.toggle('open', open);
  if (backdrop) backdrop.classList.toggle('show', open);
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}

/* ---------- page switching ---------- */

function switchPage(page) {
  document.querySelectorAll('.page').forEach(function (p) { p.classList.remove('active'); });
  document.querySelectorAll('.nav-item').forEach(function (n) { n.classList.remove('active'); });

  var target = document.getElementById('page-' + page);
  if (target) target.classList.add('active');
  var nav = document.querySelector('[data-page="' + page + '"]');
  if (nav) nav.classList.add('active');

  if (page === 'logs') startLogPolling();
  else stopLogPolling();

  if (window.matchMedia && window.matchMedia('(max-width: 900px)').matches) {
    toggleMenu(false);
  }
}

/* ---------- toast ---------- */

function showToast(msg, type) {
  type = type || 'success';
  var t = document.getElementById('toast');
  if (!t) return;
  t.textContent = msg;
  t.className = 'toast ' + type;
  t.style.display = 'block';
  setTimeout(function () { t.style.display = 'none'; }, 3000);
}

/* ---------- escaping ---------- */

function escapeHtml(str) {
  var div = document.createElement('div');
  div.textContent = str == null ? '' : String(str);
  return div.innerHTML;
}

function escapeAttr(str) {
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

/* ---------- scene labels (display only) ---------- */

var SCENE_LABELS = {
  landscape: '风景',
  portrait: '人物',
  food: '美食',
  pet: '宠物',
  architecture: '建筑',
  night: '夜景',
  document: '文档',
  other: '其他'
};

var SCENE_LEGACY_KEYS = {
  '风景': 'landscape', '风光': 'landscape', '自然': 'landscape',
  '人物': 'portrait', '人像': 'portrait',
  '美食': 'food', '食物': 'food',
  '宠物': 'pet', '动物': 'pet',
  '建筑': 'architecture',
  '夜景': 'night', '夜晚': 'night', '夜间': 'night',
  '文档': 'document', '资料': 'document', '屏幕': 'document',
  '其他': 'other', '其它': 'other'
};

function sceneLabel(scene) {
  if (scene == null) return '';
  var key = String(scene);
  if (Object.prototype.hasOwnProperty.call(SCENE_LABELS, key)) return SCENE_LABELS[key];
  var mapped = SCENE_LEGACY_KEYS[key];
  if (mapped && Object.prototype.hasOwnProperty.call(SCENE_LABELS, mapped)) {
    return SCENE_LABELS[mapped];
  }
  return key;
}

var CLASS_LABELS = {
  landscape: '风景', portrait: '人像', other: '其他', uncertain: '不确定',
  '风景': '风景', '风光': '风景', '人像': '人像', '人物': '人像',
  '其他': '其他', '其它': '其他', '不确定': '不确定'
};

function classLabel(cls) {
  if (cls == null) return '';
  var key = String(cls);
  if (Object.prototype.hasOwnProperty.call(CLASS_LABELS, key)) return CLASS_LABELS[key];
  return key;
}

/* ---------- about ---------- */

function loadAbout() {
  fetch('/api/about')
    .then(function (r) { return r.json(); })
    .then(function (d) {
      document.getElementById('about-version').textContent = 'v' + d.version;
      document.getElementById('about-desc').textContent = d.description || '-';
      document.getElementById('about-license').textContent =
        '开源协议：' + (d.license || '-') + '，自由使用、修改与分发';

      var badge = document.getElementById('about-update-badge');
      var upd = d.update || {};
      badge.className = 'update-badge';
      if (upd.latest) {
        if (upd.up_to_date) {
          badge.classList.add('ok');
          badge.textContent = '已是最新版本';
        } else {
          badge.classList.add('warn');
          badge.textContent = '发现新版本 v' + upd.latest + '，建议前往 GitHub 更新';
        }
        document.getElementById('about-checked-at').textContent =
          '检查于 ' + (upd.checked_at || '');
      } else {
        badge.classList.add('muted');
        badge.textContent = '暂无法检查更新（设备可能未联网）';
        document.getElementById('about-checked-at').textContent = '';
      }

      var links = document.getElementById('about-links');
      links.textContent = '';
      (d.links || []).forEach(function (l) {
        var a = document.createElement('a');
        a.href = l.url;
        a.target = '_blank';
        a.rel = 'noopener';
        a.className = 'about-link';
        a.textContent = l.label;
        links.appendChild(a);
      });

      var env = d.environment || {};
      document.getElementById('about-env-mode').textContent = env.mode || '-';
      document.getElementById('about-env-python').textContent =
        env.python_version ? 'Python ' + env.python_version : '-';
      document.getElementById('about-env-os').textContent = env.os || '-';
      document.getElementById('about-env-uptime').textContent = env.uptime || '-';

      var s = d.stats || {};
      document.getElementById('about-stat-index').textContent = d.index_count != null ? d.index_count : 0;
      document.getElementById('about-stat-done').textContent = s.done != null ? s.done : 0;
      document.getElementById('about-stat-pending').textContent = s.pending != null ? s.pending : 0;
      document.getElementById('about-stat-error').textContent = s.error != null ? s.error : 0;
    })
    .catch(function (e) { showToast('加载关于信息失败: ' + e.message, 'error'); });
}

/* ---------- dashboard ---------- */

function loadDashboard() {
  fetch('/api/stats')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      document.getElementById('dashboard-time').textContent = '更新于 ' + data.server_time;
      document.getElementById('stat-total').textContent = data.stats.total;
      document.getElementById('stat-index-total').textContent = data.index_count || 0;
      document.getElementById('stat-done').textContent = data.stats.done;
      var completionTotal = data.stats.completion_total != null
        ? data.stats.completion_total : data.stats.total;
      var pct;
      if (data.stats.total > 0) {
        var rate = data.stats.completion_rate != null
          ? Number(data.stats.completion_rate)
          : (completionTotal > 0 ? data.stats.done / completionTotal * 100 : 100);
        pct = rate.toFixed(1) + '%';
      } else {
        pct = '0%';
      }
      document.getElementById('stat-done-pct').textContent = '完成率 ' + pct;
      document.getElementById('stat-pending').textContent = data.stats.pending;
      document.getElementById('stat-error').textContent = data.stats.error;

      var stageStats = data.stages || data.stats.stages || {};
      var stagePrescan = document.getElementById('stage-prescan');
      if (stagePrescan) {
        stagePrescan.textContent = (stageStats.prescan_pass || 0) + ' / ' + (stageStats.prescan_excluded || 0);
      }
      var stageClass = document.getElementById('stage-class');
      if (stageClass) {
        stageClass.textContent = (stageStats.class_landscape || 0) + ' / ' +
          (stageStats.class_portrait || 0) + ' / ' +
          (stageStats.class_other || 0) + ' / ' +
          (stageStats.class_uncertain || 0);
      }
      var stageDeep = document.getElementById('stage-deep');
      if (stageDeep) {
        stageDeep.textContent = (stageStats.deep_done || 0) + ' / ' +
          (stageStats.deep_failed || 0) + ' / ' +
          (stageStats.deep_pending || 0);
      }

      document.getElementById('cfg-ollama-url').textContent = data.config.ollama_url;
      if (data.config.ollama_model) currentOllamaModel = data.config.ollama_model;

      var odot = document.getElementById('ollama-status-dot');
      var otext = document.getElementById('ollama-status-text');
      var omodelInfo = document.getElementById('ollama-models-info');

      if (data.ollama && data.ollama.running) {
        var pull = data.pull || {};
        if (pull.running) {
          odot.className = 'status-dot warn';
          otext.textContent = (pull.model || data.config.ollama_model) + ' 拉取中';
          omodelInfo.textContent = (pull.progress || 0) + '% · ' + (pull.message || '正在拉取模型…');
        } else {
          var modelReady = !!data.ollama.model_loaded;
          odot.className = 'status-dot ' + (modelReady ? 'ok' : 'warn');
          otext.textContent = data.config.ollama_model + (modelReady ? '（已安装）' : '（未安装）');
          omodelInfo.innerHTML = '已安装 ' + data.ollama.model_count + ' 个模型' +
            (modelReady ? '' : '，需拉取: <code>ollama pull ' +
              escapeHtml(data.config.ollama_model) + '</code>');
        }
      } else {
        odot.className = 'status-dot';
        otext.textContent = 'Ollama 未连接';
        omodelInfo.textContent = '请启动: ollama serve';
      }

      var nt = data.config.num_thread;
      var cc = data.config.cpu_count;
      if (nt === 0 || nt === '0') {
        document.getElementById('cfg-thread-info').textContent = 'CPU ' + cc + ' 核 | 自动检测中...';
      } else {
        document.getElementById('cfg-thread-info').textContent = 'CPU ' + cc + ' 核 | 使用 ' + nt + ' 线程';
      }
      document.getElementById('cfg-photo-dir').textContent = data.config.photo_dir;
      document.getElementById('cfg-db-size').textContent = data.db_size_kb + ' KB';
    })
    .catch(function (e) { showToast('加载面板失败: ' + e.message, 'error'); });
}

/* ---------- config ---------- */

var configDirty = false;
var configLoadSeq = 0;
var configLoadPending = false;
var configBaseline = null;

function getConfigFieldIds() {
  return [
    'cfg-photo_dir', 'cfg-project_dir', 'cfg-index_file', 'cfg-score_db', 'cfg-font_file',
    'cfg-input-ollama-url', 'cfg-ollama-timeout', 'cfg-ollama-model', 'cfg-num_thread',
    'cfg-min_score', 'cfg-decay'
  ];
}

function getMultiDeviceMode() {
  var checked = document.querySelector('input[name="cfg-multi-device-mode"]:checked');
  return checked && checked.value === 'distinct' ? 'distinct' : 'same';
}

function setMultiDeviceMode(mode) {
  var want = mode === 'distinct' ? 'distinct' : 'same';
  document.querySelectorAll('input[name="cfg-multi-device-mode"]').forEach(function (el) {
    el.checked = (el.value === want);
  });
}

function readConfigFormState() {
  var state = {};
  getConfigFieldIds().forEach(function (id) {
    var el = document.getElementById(id);
    if (el) state[id] = el.value;
  });
  state.__multiDeviceMode = getMultiDeviceMode();
  return state;
}

function configFormMatchesBaseline() {
  if (!configBaseline) return false;
  var current = readConfigFormState();
  var ids = getConfigFieldIds();
  for (var i = 0; i < ids.length; i++) {
    var id = ids[i];
    if (current[id] !== configBaseline[id]) return false;
  }
  if (current.__multiDeviceMode !== configBaseline.__multiDeviceMode) return false;
  return true;
}

function markConfigDirty() {
  if (configLoadPending) return;
  if (configBaseline && configFormMatchesBaseline()) {
    clearConfigDirty();
    return;
  }
  if (configDirty) return;
  configDirty = true;
  var bar = document.getElementById('config-savebar');
  if (bar) bar.classList.add('show');
}

function clearConfigDirty() {
  configDirty = false;
  var bar = document.getElementById('config-savebar');
  if (bar) bar.classList.remove('show');
}

function bindConfigDirtyTracking() {
  getConfigFieldIds().forEach(function (id) {
    var el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', markConfigDirty);
    el.addEventListener('change', markConfigDirty);
  });
  document.querySelectorAll('input[name="cfg-multi-device-mode"]').forEach(function (el) {
    el.addEventListener('change', markConfigDirty);
  });
}

function switchConfigTab(tab) {
  document.querySelectorAll('.cfg-tab').forEach(function (btn) {
    btn.classList.toggle('active', btn.dataset.cfgTab === tab);
  });
  document.querySelectorAll('.cfg-panel').forEach(function (panel) {
    panel.classList.toggle('active', panel.dataset.cfgPanel === tab);
  });
}

function loadConfig() {
  var seq = ++configLoadSeq;
  configLoadPending = true;
  var request = fetch('/api/config')
    .then(function (r) { return r.json(); })
    .then(function (cfg) {
      if (seq !== configLoadSeq) return;
      function v(path, def) {
        var obj = cfg;
        for (var i = 0; i < path.length; i++) {
          if (obj && typeof obj === 'object') obj = obj[path[i]];
          else return def;
        }
        return obj !== undefined && obj !== null ? obj : def;
      }

      document.getElementById('cfg-photo_dir').value = v(['paths', 'photo_dir'], '');
      document.getElementById('cfg-project_dir').value = v(['paths', 'project_dir'], '');
      document.getElementById('cfg-index_file').value = v(['paths', 'index_file'], '');
      document.getElementById('cfg-score_db').value = v(['paths', 'score_db'], '');
      document.getElementById('cfg-font_file').value = v(['paths', 'font_file'], '');
      document.getElementById('cfg-input-ollama-url').value = v(['ollama', 'base_url'], 'http://localhost:11434');
      document.getElementById('cfg-ollama-timeout').value = v(['ollama', 'timeout'], 200);
      document.getElementById('cfg-num_thread').value = v(['ollama', 'num_thread'], 4);
      document.getElementById('cfg-min_score').value = v(['scoring', 'min_score_threshold'], 0);
      document.getElementById('cfg-decay').value = v(['scoring', 'decay_factor'], 0.15);
      setMultiDeviceMode(v(['push_settings', 'multi_device_mode'], 'same'));

      var currentModel = v(['ollama', 'model'], '');
      var sel = document.getElementById('cfg-ollama-model');
      var opt = Array.from(sel.options).find(function (o) { return o.value === currentModel; });
      if (opt) opt.selected = true;

      configBaseline = readConfigFormState();
      clearConfigDirty();
      configLoadPending = false;
    })
    .catch(function (e) {
      if (seq !== configLoadSeq) return;
      configLoadPending = false;
      showToast('加载配置失败：' + e.message, 'error');
    });

  loadModels();
  loadDeviceManager();
  loadDevices();
  return request;
}

function resetConfig() {
  clearConfigDirty();
  loadConfig();
  showToast('已重置为当前配置');
}

function saveConfig() {
  function path(id) { return document.getElementById(id).value; }
  function num(id) { return parseInt(document.getElementById(id).value) || 0; }

  var cfg = {
    paths: {
      photo_dir: path('cfg-photo_dir'),
      project_dir: path('cfg-project_dir'),
      index_file: path('cfg-index_file'),
      score_db: path('cfg-score_db'),
      font_file: path('cfg-font_file')
    },
    ollama: {
      base_url: path('cfg-input-ollama-url'),
      model: document.getElementById('cfg-ollama-model').value,
      timeout: num('cfg-ollama-timeout'),
      num_thread: num('cfg-num_thread')
    },
    scoring: {
      min_score_threshold: num('cfg-min_score'),
      decay_factor: parseFloat(path('cfg-decay')) || 0.15
    },
    push_settings: {
      multi_device_mode: getMultiDeviceMode()
    }
  };

  fetch('/api/config', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(cfg)
  })
    .then(function (r) { return r.json(); })
    .then(function (data) {
      if (data.success) {
        showToast('配置已保存');
        configBaseline = readConfigFormState();
        clearConfigDirty();
        loadConfig();
      } else {
        showToast('保存失败：' + (data.error || '未知错误'), 'error');
      }
    })
    .catch(function (e) { showToast('保存失败：' + e.message, 'error'); });
}

/* ---------- models ---------- */

function loadModels() {
  var sel = document.getElementById('cfg-ollama-model');
  if (!sel) return;
  fetch('/api/models')
    .then(function (r) { return r.json(); })
    .then(function (data) { renderModels(data); })
    .catch(function () {
      sel.innerHTML = '<option value="">连接 Ollama 失败</option>';
      sel.disabled = false;
      var rl = document.getElementById('rec-model-list');
      if (rl) rl.innerHTML = '<div class="hint">连接 Ollama 失败，无法获取模型列表</div>';
    });
}

function renderModels(data) {
  data = data || {};
  var sel = document.getElementById('cfg-ollama-model');
  if (!sel) return;
  var installed = data.models || [];
  var list = installed.slice();
  if (data.current && list.indexOf(data.current) === -1) list.push(data.current);
  var keep = list.indexOf(sel.value) !== -1 ? sel.value : null;

  sel.disabled = false;
  if (list.length === 0) {
    sel.innerHTML = '<option value="">无可用模型</option>';
  } else {
    var want = keep || data.current;
    sel.innerHTML = list.map(function (m) {
      var missing = installed.indexOf(m) === -1 ? '（未安装）' : '';
      return '<option value="' + m + '"' + (m === want ? ' selected' : '') + '>' + m + missing + '</option>';
    }).join('');
  }

  var rl = document.getElementById('rec-model-list');
  if (rl && data.recommended) {
    rl.innerHTML = data.recommended.map(function (m) {
      var isInstalled = !!m.installed;
      var isCurrent = m.name === data.current;
      var state = '';
      if (isCurrent) state = '<span class="mi-state cur">使用中</span>';
      else if (isInstalled) state = '<span class="mi-state ok">已安装</span>';
      var btn = (isInstalled && isCurrent) ? ''
        : '<button class="btn btn-ghost btn-sm" onclick="pullModel(\'' + m.name + '\')"' +
          (data.pulling ? ' disabled' : '') + '>' +
          '<svg class="ic"><use href="#i-download"/></svg>' +
          (isInstalled ? '重新拉取' : '拉取') + '</button>';
      return '<div class="model-item">' +
        '<div class="mi-info">' +
          '<div class="mi-name">' + m.name +
            (m.default ? '<span class="mi-badge">默认</span>' : '') + '</div>' +
          '<div class="mi-desc">' + m.size + ' · ' + m.desc + '</div>' +
        '</div>' +
        '<div class="mi-act">' + state + btn + '</div>' +
      '</div>';
    }).join('');
  }

  var pg = document.getElementById('pull-progress-group');
  var cbtn = document.getElementById('custom-pull-btn');
  if (cbtn) cbtn.disabled = !!data.pulling;
  var info = data.pull_info || {};
  if (pg) {
    if (data.pulling || info.error) {
      pg.style.display = '';
      document.getElementById('pull-model-name').textContent = info.model || '';
      document.getElementById('pull-fill').style.width =
        (data.pulling ? (info.progress || 0) : 100) + '%';
      var pt = document.getElementById('pull-text');
      if (info.error && !data.pulling) {
        pt.className = 'pull-text err';
        pt.textContent = info.error;
      } else {
        pt.className = 'pull-text';
        pt.textContent = (info.progress || 0) + '% · ' + (info.message || '');
      }
    } else {
      pg.style.display = 'none';
    }
  }

  if (data.pulling) setTimeout(loadModels, 3000);
}

function pullModel(model) {
  model = (model || '').trim();
  if (!model) {
    var inp = document.getElementById('cfg-custom-model');
    model = inp ? inp.value.trim() : '';
  }
  if (!model) {
    showToast('请先填写要拉取的模型名称', 'error');
    return;
  }
  var btn = document.getElementById('custom-pull-btn');
  if (btn) btn.disabled = true;
  fetch('/api/models/pull', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model: model })
  })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (btn) btn.disabled = false;
      showToast(d.message || '已触发拉取', d.success ? 'success' : 'error');
      loadModels();
      var inp = document.getElementById('cfg-custom-model');
      if (d.success && inp) inp.value = '';
    })
    .catch(function () {
      if (btn) btn.disabled = false;
      showToast('触发拉取失败', 'error');
    });
}

function pullCustomModel() {
  var inp = document.getElementById('cfg-custom-model');
  var name = inp ? inp.value.trim() : '';
  if (!name) {
    showToast('请填写准确的模型名称（含冒号尺寸，如 qwen3.5:0.6b）', 'error');
    if (inp) inp.focus();
    return;
  }
  pullModel(name);
}

/* ---------- logs ---------- */

var logInterval = null;
var logAutoRefresh = true;
var logLinesCache = [];
var logLoaded = false;

function logLevelOf(line) {
  if (/\[(ERROR|FATAL|CRITICAL)\]|\b(ERROR|FATAL|CRITICAL)\b|错误|失败|❌|Traceback|Exception/i.test(line)) return 'error';
  if (/\[(WARN|WARNING)\]|\bWARN(ING)?\b|警告|⚠/i.test(line)) return 'warn';
  if (/\[DEBUG\]|\bDEBUG\b/i.test(line)) return 'debug';
  return 'info';
}

function logTagOf(line, level) {
  if (level === 'error') return 'ERROR';
  if (level === 'warn') return 'WARN';
  if (level === 'debug') return 'DEBUG';
  return '';
}

function getFilteredLogLines() {
  var searchEl = document.getElementById('log-search');
  var levelEl = document.getElementById('log-level');
  var search = searchEl ? searchEl.value.trim().toLowerCase() : '';
  var level = levelEl ? levelEl.value : '';
  return logLinesCache.filter(function (line) {
    if (search && line.toLowerCase().indexOf(search) === -1) return false;
    if (level && logLevelOf(line) !== level) return false;
    return true;
  });
}

function renderLogLines() {
  var container = document.getElementById('log-container');
  if (!container) return;
  var lines = getFilteredLogLines();
  container.textContent = '';

  if (!lines.length) {
    var empty = document.createElement('div');
    empty.className = 'empty-state';
    empty.textContent = logLinesCache.length ? '没有匹配的日志' : '暂无日志';
    container.appendChild(empty);
    return;
  }

  var frag = document.createDocumentFragment();
  lines.forEach(function (line) {
    var level = logLevelOf(line);
    var tag = logTagOf(line, level);
    var row = document.createElement('div');
    row.className = 'log-line lv-' + level;
    if (tag) {
      var tagEl = document.createElement('span');
      tagEl.className = 'log-tag';
      tagEl.textContent = tag;
      row.appendChild(tagEl);
    }
    var textEl = document.createElement('span');
    textEl.className = 'log-text';
    textEl.textContent = line;
    row.appendChild(textEl);
    frag.appendChild(row);
  });
  container.appendChild(frag);
  container.scrollTop = 0;
}

function loadLogs() {
  var container = document.getElementById('log-container');
  if (!container) return;
  if (!logLoaded) {
    container.innerHTML = '<div class="loading"><div class="spinner"></div>加载日志中...</div>';
  }
  fetch('/api/logs')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      var raw = data.logs || '';
      logLinesCache = raw.replace(/\r/g, '').split('\n');
      if (logLinesCache.length && logLinesCache[logLinesCache.length - 1] === '') {
        logLinesCache.pop();
      }
      logLoaded = true;
      renderLogLines();
    })
    .catch(function () {
      logLinesCache = [];
      logLoaded = true;
      var container2 = document.getElementById('log-container');
      if (!container2) return;
      container2.textContent = '';
      var err = document.createElement('div');
      err.className = 'empty-state result-error';
      err.textContent = '加载日志失败';
      container2.appendChild(err);
    });
}

function startLogPolling() {
  if (logInterval) return;
  if (!logAutoRefresh) return;
  loadLogs();
  logInterval = setInterval(loadLogs, 10000);
}

function stopLogPolling() {
  if (logInterval) {
    clearInterval(logInterval);
    logInterval = null;
  }
}

function toggleLogAutoRefresh(el) {
  logAutoRefresh = el ? !!el.checked : !logAutoRefresh;
  if (!logAutoRefresh) {
    stopLogPolling();
    return;
  }
  var page = document.getElementById('page-logs');
  if (page && page.classList.contains('active')) {
    stopLogPolling();
    startLogPolling();
  }
}

function copyLogs() {
  var text = getFilteredLogLines().join('\n');
  if (!text) {
    showToast('没有可复制的日志', 'error');
    return;
  }

  function done() { showToast('日志已复制'); }

  function fallback() {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      done();
    } catch (e) {
      showToast('复制失败', 'error');
    }
    document.body.removeChild(ta);
  }

  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done).catch(fallback);
  } else {
    fallback();
  }
}

/* ---------- rescan confirm ---------- */

var currentOllamaModel = '';

function openRescanConfirm() {
  var label = document.getElementById('rescan-model-label');
  if (label) label.textContent = currentOllamaModel || '当前配置模型';
  fetch('/api/stats')
    .then(function (r) { return r.json(); })
    .then(function (d) {
      var m = d && d.config && d.config.ollama_model;
      if (m) {
        currentOllamaModel = m;
        if (label) label.textContent = m;
      }
    })
    .catch(function () {});
  var modal = document.getElementById('rescan-modal');
  if (modal) modal.classList.add('show');
}

function closeRescanModal() {
  var modal = document.getElementById('rescan-modal');
  if (modal) modal.classList.remove('show');
}

function confirmRescan() {
  closeRescanModal();
  runLongTask('rescan', document.getElementById('rescan-confirm-btn'));
}

/* ---------- actions ---------- */

function runAction(action, btn) {
  btn = btn || (window.event ? (window.event.currentTarget || window.event.target) : null);
  var origHtml = btn ? btn.innerHTML : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '执行中...';
  }

  var resultDiv = document.getElementById('action-result');
  if (!resultDiv) return;
  resultDiv.style.display = 'block';
  resultDiv.innerHTML = '<div class="result-head">执行中...</div>';

  fetch('/api/action/' + action, { method: 'POST' })
    .then(function (r) { return r.json(); })
    .then(function (data) {
      var lines = [];
      if (data.stdout) lines.push(escapeHtml(data.stdout));
      if (data.stderr) lines.push('<span class="result-error">' + escapeHtml(data.stderr) + '</span>');
      if (!lines.length) lines.push('<span class="muted">（无输出）</span>');
      resultDiv.innerHTML = '<div class="result-head">执行结果</div>' +
        '<div class="result-body">' + lines.join('\n') + '</div>';

      if (data.success) showToast('执行成功');
      else showToast('执行完毕（有错误）', 'error');
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
      loadDashboard();
    })
    .catch(function (e) {
      resultDiv.innerHTML = '<div class="result-head">执行结果</div>' +
        '<div class="result-body result-error">请求失败: ' + escapeHtml(e.message) + '</div>';
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
    });
}

/* ---------- progress ---------- */

var progressInterval = null;
var currentPaused = false;
var currentRunning = false;

function runLongTask(action, btn) {
  btn = btn || (window.event ? (window.event.currentTarget || window.event.target) : null);
  var origHtml = btn ? btn.innerHTML : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '启动中...';
  }

  fetch('/api/action/' + action, { method: 'POST' })
    .then(function (r) { return r.json(); })
    .then(function (data) {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
      if (data.success) {
        showToast(data.message || '任务已启动');
        showProgress(true);
        startProgressPolling();
        switchPage('dashboard');
      } else {
        showToast(data.error || '启动失败', 'error');
      }
    })
    .catch(function (e) {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
      showToast(e.message, 'error');
    });
}

function stopTask() {
  fetch('/api/action/stop', { method: 'POST' })
    .then(function (r) { return r.json(); })
    .then(function (data) {
      if (data.success) showToast('正在停止，保存断点后退出…');
      else showToast(data.message || '没有运行中的任务', 'error');
    });
}

function togglePauseTask() {
  var url = currentPaused ? '/api/action/resume' : '/api/action/pause';
  fetch(url, { method: 'POST' })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (d.success) showToast(currentPaused ? '任务已继续' : '已暂停，系统资源已让出');
      else showToast(d.error || d.message || '操作失败', 'error');
    })
    .catch(function (e) { showToast(e.message, 'error'); });
}

function setPauseButtonState(paused, running) {
  document.querySelectorAll('#btn-pause-task, #trb-btn-pause').forEach(function (btn) {
    if (!btn) return;
    btn.style.display = running ? '' : 'none';
    btn.innerHTML = paused
      ? '<svg class="ic"><use href="#i-play"/></svg> 继续'
      : '<svg class="ic"><use href="#i-pause"/></svg> 暂停';
  });
}

function showProgress(visible) {
  var el = document.getElementById('progress-section');
  if (el) el.style.display = visible ? 'block' : 'none';
}

function syncRunningBanner(p) {
  var banner = document.getElementById('task-running-banner');
  if (!banner) return;
  if (p.running) {
    banner.style.display = 'block';
    document.getElementById('trb-icon').textContent = p.source === 'scheduled' ? '定时' : '手动';
    document.getElementById('trb-label').textContent =
      (p.source === 'scheduled' ? '[定时] ' : '') + (p.label || '任务执行中');
    var st = document.getElementById('trb-status');
    st.textContent = p.paused ? '已暂停' : (p.status_text || '运行中');
    st.style.color = p.paused ? 'var(--yellow)' : 'var(--green)';
    var percent = p.percent || 0;
    document.getElementById('trb-bar').style.width = percent + '%';
    document.getElementById('trb-percent').textContent = percent + '%';
    var info = [];
    if (p.total) info.push((p.current || 0) + '/' + p.total + ' 张');
    info.push(p.elapsed_min ? '已用 ' + Math.round(p.elapsed_min) + ' 分钟' : '启动中…');
    if (p.remaining_min) info.push('剩余约 ' + Math.round(p.remaining_min) + ' 分钟');
    document.getElementById('trb-info').textContent = info.join(' · ');
  } else {
    banner.style.display = 'none';
  }
}

function updateProgress(data) {
  var p = data;
  currentPaused = !!(p.paused && p.running);
  currentRunning = !!p.running;

  document.getElementById('progress-bar').style.width = p.percent + '%';
  document.getElementById('p-current').textContent = p.current || '-';
  document.getElementById('p-total').textContent = p.total || '-';
  document.getElementById('p-percent').textContent = p.percent ? p.percent + '%' : '-';
  document.getElementById('p-avg').textContent = p.avg_time ? p.avg_time.toFixed(1) : '-';
  document.getElementById('p-elapsed').textContent = p.elapsed_min ? p.elapsed_min.toFixed(1) : '-';
  document.getElementById('p-remaining').textContent = p.remaining_min ? p.remaining_min.toFixed(0) : '-';
  document.getElementById('p-success').textContent = p.success || 0;
  document.getElementById('p-errors').textContent = p.errors || 0;
  document.getElementById('p-last-photo').textContent = p.last_photo || '-';

  var st = p.stages || {};
  var stageActions = { rescan: 1, score_auto: 1, score_run: 1, score_full: 1, score_trial: 1, retry: 1, rescore: 1 };
  var hasStageData = !!(st.prescan_pass || st.prescan_excluded || st.class_landscape ||
    st.class_portrait || st.class_other || st.class_uncertain || st.deep_done || st.deep_failed);
  var stagesEl = document.getElementById('progress-stages');
  if (stagesEl) {
    stagesEl.style.display = (hasStageData || stageActions[p.action]) ? 'flex' : 'none';
  }
  var psPrescan = document.getElementById('ps-prescan');
  var psClassify = document.getElementById('ps-classify');
  var psDeep = document.getElementById('ps-deep');
  if (psPrescan) {
    psPrescan.textContent = '通过 ' + (st.prescan_pass || 0) + ' / 排除 ' + (st.prescan_excluded || 0);
  }
  if (psClassify) {
    psClassify.textContent = '风景 ' + (st.class_landscape || 0) +
      ' / 人像 ' + (st.class_portrait || 0) +
      ' / 其他 ' + (st.class_other || 0) +
      ' / 不确定 ' + (st.class_uncertain || 0);
  }
  if (psDeep) {
    psDeep.textContent = '完成 ' + (st.deep_done || 0) + ' / 失败 ' + (st.deep_failed || 0);
  }

  document.getElementById('progress-source-badge').style.display =
    p.source === 'scheduled' ? 'inline' : 'none';
  document.getElementById('progress-title').textContent =
    (p.source === 'scheduled' ? '[定时] ' : '') + (p.label || '任务执行中');
  setPauseButtonState(currentPaused, currentRunning);
  syncRunningBanner(p);

  var statusEl = document.getElementById('progress-status');
  var actionPrimary = document.querySelector('#action-grid .btn-primary');

  if (p.running) {
    if (p.paused) {
      statusEl.textContent = '已暂停（资源已让出）';
      statusEl.style.color = 'var(--yellow)';
    } else {
      statusEl.textContent = p.status_text || '运行中';
      statusEl.style.color = 'var(--green)';
    }
    if (actionPrimary) actionPrimary.textContent = '执行中';
  } else {
    if (p.interrupted) {
      statusEl.textContent = p.status_text || '已中断';
      statusEl.style.color = 'var(--yellow)';
      showToast(p.status_text || '任务中断', 'warning');
      setTimeout(function () { showProgress(false); }, 30000);
    } else {
      statusEl.textContent = p.status_text || '已完成';
      statusEl.style.color = 'var(--text-2)';
      showToast(p.status_text || '任务完成');
      setTimeout(function () { showProgress(false); }, 10000);
    }
    stopProgressPolling();
    setPauseButtonState(false, false);
    if (actionPrimary) actionPrimary.textContent = '执行';
    loadDashboard();
    refreshPendingCount();
    loadTodayPush();
    var galleryPage = document.getElementById('page-gallery');
    if (galleryPage && galleryPage.classList.contains('active')) loadGallery();
  }
}

function startProgressPolling() {
  if (progressInterval) return;
  pollProgress();
  progressInterval = setInterval(pollProgress, 2000);
}

function pollProgress() {
  fetch('/api/progress')
    .then(function (r) { return r.json(); })
    .then(function (data) { updateProgress(data); })
    .catch(function () {});
}

function stopProgressPolling() {
  if (progressInterval) {
    clearInterval(progressInterval);
    progressInterval = null;
  }
}

/* ---------- today push ---------- */

function todayModeInfo(mode) {
  if (mode === 'same') return { label: '相同照片', cls: 'mode-same' };
  if (mode === 'distinct') return { label: '不同照片', cls: 'mode-distinct' };
  return { label: '单设备', cls: 'mode-single' };
}

function todayThumbHtml(item, small) {
  var cls = 'today-thumb' + (small ? ' today-thumb-sm' : '');
  if (item.rel_path) {
    // v1.5.10：直接展示实际推送到设备的画面（裁切/缩放/水印后），方便确认取景范围
    var url = '/api/today-push/thumb?rel_path=' + encodeURIComponent(item.rel_path);
    if (item.ts) url += '&v=' + encodeURIComponent(item.ts);
    return '<div class="' + cls + '"><img src="' + url +
      '" loading="lazy" alt="实际推送画面" title="实际推送画面（裁切/缩放/水印后）" onerror="this.parentElement.classList.add(\'is-missing\'); this.remove();">' +
      '<span class="today-thumb-fallback">无缩略图</span></div>';
  }
  if (item.file_hash) {
    var size = small ? 480 : 960;
    return '<div class="' + cls + '"><img src="/api/photo/thumb?hash=' +
      encodeURIComponent(item.file_hash) + '&size=' + size +
      '" loading="lazy" alt="" onerror="this.parentElement.classList.add(\'is-missing\'); this.remove();">' +
      '<span class="today-thumb-fallback">无缩略图</span></div>';
  }
  return '<div class="' + cls + '"><div class="empty-state today-thumb-empty">无缩略图</div></div>';
}

function todayInfoHtml(item, includeDevice, deviceItems) {
  var scoreClass = item.score == null ? ''
    : item.score >= 8 ? 'score-high'
    : item.score >= 6 ? 'score-mid' : 'score-low';

  var meta = [];
  if (includeDevice && item.device) meta.push(escapeHtml(item.device));
  if (item.shoot_date) meta.push(escapeHtml(item.shoot_date));
  if (item.scene) meta.push(escapeHtml(sceneLabel(item.scene)));

  var html = '<div class="today-info">' +
    '<div class="today-title-row">' +
      '<div class="today-filename">' + escapeHtml(item.file_name || '') + '</div>' +
      '<div class="today-score ' + scoreClass + '">' +
        (item.score != null ? Number(item.score).toFixed(1) : '-') + '</div>' +
    '</div>' +
    (meta.length ? '<div class="today-meta">' + meta.join(' · ') + '</div>' : '');

  if (deviceItems && deviceItems.length) {
    var devices = [];
    deviceItems.forEach(function (it) {
      if (!it.device) return;
      var entry = null;
      devices.forEach(function (d) { if (d.name === it.device) entry = d; });
      if (!entry) {
        entry = { name: it.device, failed: it.success === false, relPath: it.rel_path || '' };
        devices.push(entry);
      }
      if (it.success === false) {
        entry.failed = true;
        entry.relPath = it.rel_path || entry.relPath;
      }
    });
    if (devices.length) {
      html += '<div class="today-device-badges">' +
        '<span class="today-device-label">推送设备</span>' +
        devices.map(function (d) {
          return '<span class="today-device-badge' + (d.failed ? ' is-failed' : '') + '">' +
            escapeHtml(d.name) + (d.failed ? ' · 失败' : '') + '</span>';
        }).join('') +
      '</div>';
      var failedDevices = devices.filter(function (d) { return d.failed; });
      if (failedDevices.length) {
        html += '<div class="today-fail-row">' + failedDevices.map(function (d) {
          return '<button type="button" class="btn btn-ghost btn-sm today-retry-btn" data-device="' +
            escapeAttr(d.name) + '" data-rel="' + escapeAttr(d.relPath) +
            '" onclick="retryPushFromBtn(this)">重试 ' + escapeHtml(d.name) + '</button>';
        }).join('') + '</div>';
      }
    }
  } else if (item.success === false) {
    html += '<div class="today-fail-row">' +
      '<span class="today-fail-tag">' + escapeHtml(item.error || '推送失败') + '</span>' +
      (item.device
        ? '<button type="button" class="btn btn-ghost btn-sm today-retry-btn" data-device="' +
          escapeAttr(item.device) + '" data-rel="' + escapeAttr(item.rel_path || '') +
          '" onclick="retryPushFromBtn(this)">重试</button>'
        : '') +
    '</div>';
  }

  html +=
    (item.description ? '<div class="today-desc">' + escapeHtml(item.description) + '</div>' : '') +
    (item.tags ? '<div class="today-note">标签：' + escapeHtml(item.tags) + '</div>' : '') +
    (item.highlights ? '<div class="today-note">亮点：' + escapeHtml(item.highlights) + '</div>' : '') +
    (!item.matched && item.file_name
      ? '<div class="today-note result-error">评分库中未找到该照片的识别信息</div>'
      : '') +
    '</div>';
  return html;
}

function buildTodayGroups(items, deviceOrder) {
  // 按设备聚合：items 已按最新在前返回，每台设备只取首次出现的一条作为该设备最新记录
  var entries = [];
  var seen = {};
  (items || []).forEach(function (item, idx) {
    var device = item.device || '';
    var key = device ? 'device:' + device : '__unknown__';
    if (seen[key]) return;
    seen[key] = true;
    entries.push({ device: device, item: item, index: idx });
  });

  // 按配置页设备顺序排列；配置中已删除/未知的设备排最后并保持最新推送时间倒序
  var orderMap = {};
  var hasOrder = false;
  if (deviceOrder && deviceOrder.length) {
    deviceOrder.forEach(function (name, i) {
      if (name && orderMap[name] === undefined) {
        orderMap[name] = i;
        hasOrder = true;
      }
    });
  }
  if (hasOrder) {
    entries.sort(function (a, b) {
      var ai = a.device ? orderMap[a.device] : undefined;
      var bi = b.device ? orderMap[b.device] : undefined;
      var aKnown = ai !== undefined;
      var bKnown = bi !== undefined;
      if (aKnown && bKnown) return ai - bi;
      if (aKnown !== bKnown) return aKnown ? -1 : 1;
      return a.index - b.index;
    });
  }

  var snapshot = entries.map(function (e) { return e.item; });
  var mode = 'single';
  if (snapshot.length > 1) {
    var first = snapshot[0];
    var sameBatch = !!first.batch_id && first.mode === 'same';
    if (sameBatch) {
      snapshot.forEach(function (it) {
        if (it.mode !== 'same' || it.batch_id !== first.batch_id) sameBatch = false;
      });
    }
    mode = sameBatch ? 'same' : 'distinct';
  }

  // API 返回的 items[0] 为快照中最新一条记录（按时间倒序首条必然属于快照）
  var latestTime = items && items.length ? (items[0].ts || '') : '';
  return [{
    batchId: mode === 'same' ? (snapshot[0].batch_id || '') : '',
    items: snapshot,
    time: latestTime,
    mode: mode
  }];
}

function renderTodayGroup(group) {
  var mode = group.mode === 'same' || group.mode === 'distinct' ? group.mode : 'single';
  var modeInfo = todayModeInfo(mode);
  var first = group.items[0];
  var timeLabel = group.time ? group.time.slice(11, 16) : '';

  var head = '<div class="today-batch-head">' +
    '<span class="today-mode-tag ' + modeInfo.cls + '">' + modeInfo.label + '</span>' +
    (timeLabel ? '<span class="today-batch-time">' + escapeHtml(timeLabel) + '</span>' : '') +
    (mode === 'same' || mode === 'distinct'
      ? '<span class="today-batch-count">' + group.items.length + ' 台设备</span>'
      : '') +
  '</div>';

  if (mode === 'distinct') {
    var rows = group.items.map(function (item) {
      var itemTime = item.ts ? String(item.ts).slice(11, 16) : '';
      var failed = item.success === false;
      return '<div class="today-distinct-row">' +
        '<div class="today-device-cell"><span class="today-device-badge' +
          (failed ? ' is-failed' : '') + '">' +
          escapeHtml(item.device || '未知设备') + '</span>' +
          (itemTime
            ? '<span class="today-device-time">' + escapeHtml(itemTime) + '</span>'
            : '') +
        '</div>' +
        todayThumbHtml(item, true) +
        todayInfoHtml(item, false) +
      '</div>';
    }).join('');
    return '<div class="today-batch mode-distinct-batch">' + head +
      '<div class="today-distinct-list">' + rows + '</div></div>';
  }

  if (mode === 'same') {
    return '<div class="today-batch mode-same-batch">' + head +
      '<div class="today-push-inner today-compact">' +
        todayThumbHtml(first, true) +
        todayInfoHtml(first, false, group.items) +
      '</div></div>';
  }

  return '<div class="today-batch mode-single-batch">' + head +
    '<div class="today-push-inner today-compact">' +
      todayThumbHtml(first, true) +
      todayInfoHtml(first, true) +
    '</div></div>';
}

function renderTodayDateOptions(dates, current, today) {
  var sel = document.getElementById('today-push-date');
  if (!sel) return;
  var list = (dates || []).slice();
  if (today && list.indexOf(today) === -1) list.unshift(today);
  if (current && list.indexOf(current) === -1) list.unshift(current);
  var key = list.join(',');
  if (sel.getAttribute('data-dates') !== key || !sel.options.length) {
    sel.innerHTML = '';
    list.forEach(function (d) {
      var opt = document.createElement('option');
      opt.value = d;
      opt.textContent = d === today ? '今天' : d;
      sel.appendChild(opt);
    });
    sel.setAttribute('data-dates', key);
  }
  sel.style.display = list.length > 1 ? '' : 'none';
  if (current) sel.value = current;
}

function fetchTodayDeviceOrder() {
  return fetch('/api/devices')
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (data) {
      if (!data || !Array.isArray(data.configs)) return [];
      return data.configs.map(function (d) {
        return d && d.name ? String(d.name) : '';
      }).filter(function (name) { return !!name; });
    })
    .catch(function () { return []; });
}

function loadTodayPush() {
  var body = document.getElementById('today-push-body');
  if (!body) return;
  var dateSel = document.getElementById('today-push-date');
  var selected = dateSel ? dateSel.value : '';
  var url = '/api/today-push' + (selected ? '?date=' + encodeURIComponent(selected) : '');
  Promise.all([
    fetch(url).then(function (r) { return r.json(); }),
    fetchTodayDeviceOrder()
  ])
    .then(function (results) {
      var data = results[0] || {};
      var deviceOrder = results[1] || [];
      var currentDate = data.date || '';
      var today = data.today || '';
      renderTodayDateOptions(data.dates || [], currentDate, today);
      var items = data.items || [];
      if (!items.length) {
        document.getElementById('today-push-meta').textContent = '';
        var isEmptyToday = !today || currentDate === today;
        body.innerHTML = '<div class="empty-state">' +
          (isEmptyToday ? '今日尚未推送' : '该日期没有推送记录') + '</div>';
        return;
      }

      var groups = buildTodayGroups(items, deviceOrder);
      var latest = groups[0];
      var isToday = !today || currentDate === today;
      var metaParts = [(isToday ? '今日共 ' : currentDate + ' 共 ') + items.length + ' 次推送'];
      if (latest.items.length > 1) metaParts.push('最近 ' + latest.items.length + ' 台设备');
      document.getElementById('today-push-meta').textContent = metaParts.join(' · ');
      // 按每台设备最新一次推送聚合展示：相同照片一张，不同照片每台一行
      body.innerHTML = '<div class="today-batches">' +
        renderTodayGroup(latest) +
      '</div>';
    })
    .catch(function () {
      body.innerHTML = '<div class="empty-state result-error">加载失败</div>';
    });
}

function retryPushFromBtn(btn) {
  var device = btn.getAttribute('data-device') || '';
  var relPath = btn.getAttribute('data-rel') || '';
  if (!device || !relPath) {
    showToast('缺少设备或照片信息，无法重试', 'error');
    return;
  }
  var original = btn.textContent;
  btn.disabled = true;
  btn.textContent = '重试中…';
  fetch('/api/push/retry', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ device: device, rel_path: relPath })
  })
    .then(function (r) {
      return r.json().catch(function () { return { success: false, error: 'HTTP ' + r.status }; });
    })
    .then(function (data) {
      if (data.success) {
        showToast(data.message || '已重新推送');
        loadTodayPush();
        loadDashboard();
      } else {
        showToast(data.error || data.message || '重试失败', 'error');
        btn.disabled = false;
        btn.textContent = original;
        loadTodayPush();
      }
    })
    .catch(function (e) {
      showToast('重试失败：' + e.message, 'error');
      btn.disabled = false;
      btn.textContent = original;
    });
}

/* ---------- gallery ---------- */

var galleryOffset = 0;
var GALLERY_LIMIT = 50;
var galleryReqSeq = 0;

function loadGallery() {
  galleryOffset = 0;
  var grid = document.getElementById('gallery-grid');
  if (grid) {
    grid.innerHTML = '<div class="loading" style="grid-column:1/-1;">' +
      '<div class="spinner"></div>加载中...</div>';
  }
  _fetchGallery();
}

function loadGalleryMore() {
  _fetchGallery();
}

function _fetchGallery() {
  var reqSeq = ++galleryReqSeq;
  var sort = document.getElementById('gallery-sort').value;
  var scene = document.getElementById('gallery-scene').value;
  var yearSel = document.getElementById('gallery-year');
  var year = yearSel ? yearSel.value : '';
  var minScore = document.getElementById('gallery-min-score').value;
  var search = document.getElementById('gallery-search').value.trim();

  var url = '/api/scored-photos?sort=' + sort + '&limit=' + GALLERY_LIMIT + '&offset=' + galleryOffset;
  if (scene) url += '&scene=' + encodeURIComponent(scene);
  if (year) url += '&year=' + encodeURIComponent(year);
  if (minScore) url += '&min_score=' + minScore;
  if (search) url += '&search=' + encodeURIComponent(search);

  var grid = document.getElementById('gallery-grid');
  var moreBtn = document.getElementById('gallery-more');

  fetch(url)
    .then(function (r) { return r.json(); })
    .then(function (data) {
      // 筛选/排序连续切换时丢弃过期响应，避免旧结果覆盖新结果
      if (reqSeq !== galleryReqSeq) return;
      if (galleryOffset === 0) {
        grid.innerHTML = '';
        var sceneSel = document.getElementById('gallery-scene');
        if (sceneSel.options.length === 1 && data.scenes) {
          data.scenes.forEach(function (s) {
            var opt = document.createElement('option');
            opt.value = s;
            opt.textContent = sceneLabel(s);
            sceneSel.appendChild(opt);
          });
        }
        var yearSel = document.getElementById('gallery-year');
        if (yearSel && yearSel.options.length === 1 && data.years && data.years.length) {
          data.years.forEach(function (y) {
            var opt = document.createElement('option');
            opt.value = y;
            opt.textContent = y + ' 年';
            yearSel.appendChild(opt);
          });
        }
        document.getElementById('gallery-total').textContent =
          '共 ' + data.total + ' 张已评分照片';
      }

      if (data.photos.length === 0) {
        if (galleryOffset === 0) {
          grid.innerHTML = '<div class="empty-state" style="grid-column:1/-1;">暂无已评分照片</div>';
        }
        moreBtn.style.display = 'none';
        return;
      }

      data.photos.forEach(function (p) {
        var card = document.createElement('div');
        card.className = 'gallery-card';
        card.setAttribute('role', 'button');
        card.setAttribute('tabindex', '0');
        card.setAttribute('aria-label', '查看照片详情：' + (p.file_name || '未命名照片'));

        var scoreClass = p.score == null ? ''
          : p.score >= 8 ? 'score-high'
          : p.score >= 6 ? 'score-mid' : 'score-low';

        var thumb = p.file_hash
          ? '<div class="gallery-thumb-wrap">' +
              '<img class="gallery-thumb" src="/api/photo/thumb?hash=' +
              encodeURIComponent(p.file_hash) +
              '" loading="lazy" alt="" onerror="this.closest(\'.gallery-thumb-wrap\').classList.add(\'is-missing\'); this.remove();">' +
              '<span class="gallery-thumb-missing">无缩略图</span>' +
            '</div>'
          : '<div class="gallery-thumb-wrap is-missing"><span class="gallery-thumb-missing">无缩略图</span></div>';

        card.innerHTML = thumb +
          '<span class="gallery-score score-badge ' + scoreClass + '">' +
            (p.score != null ? Number(p.score).toFixed(1) : '-') + '</span>' +
          '<span class="gallery-hint">查看详情</span>' +
          '<div class="gallery-caption">' +
            '<span class="gallery-title">' + escapeHtml(p.file_name || '') + '</span>' +
            (p.shoot_date ? '<span class="gallery-date">' + escapeHtml(p.shoot_date) + '</span>' : '') +
          '</div>';

        card.addEventListener('click', function () { openPhotoDrawer(p, card); });
        card.addEventListener('keydown', function (e) {
          if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') {
            e.preventDefault();
            openPhotoDrawer(p, card);
          }
        });

        grid.appendChild(card);
      });

      galleryOffset += data.photos.length;
      moreBtn.style.display = (galleryOffset < data.total) ? 'block' : 'none';
    })
    .catch(function (e) {
      if (reqSeq !== galleryReqSeq) return;
      grid.innerHTML = '<div class="empty-state result-error" style="grid-column:1/-1;">' +
        '加载失败: ' + escapeHtml(e.message) + '</div>';
    });
}

/* ---------- photo drawer ---------- */

var photoDrawerTrigger = null;

function openPhotoDrawer(photo, trigger) {
  photo = photo || {};
  var overlay = document.getElementById('photo-drawer');
  var body = document.getElementById('photo-drawer-body');
  if (!overlay || !body) return;
  photoDrawerTrigger = trigger || null;

  var scoreClass = photo.score == null ? ''
    : photo.score >= 8 ? 'score-high'
    : photo.score >= 6 ? 'score-mid' : 'score-low';
  var scoreText = photo.score != null ? Number(photo.score).toFixed(1) : '-';

  var metaBits = [];
  if (photo.shoot_date) {
    metaBits.push('<span class="mono">' + escapeHtml(photo.shoot_date) + '</span>');
  }
  if (photo.scene) {
    metaBits.push('<span class="tag">' + escapeHtml(sceneLabel(photo.scene)) + '</span>');
  }
  if (photo.classification) {
    metaBits.push('<span class="tag">分类 ' + escapeHtml(classLabel(photo.classification)) + '</span>');
  }
  if (photo.model) {
    metaBits.push('<span class="mono">' + escapeHtml(photo.model) + '</span>');
  }

  var dimDefs = [
    ['emotion', '情绪价值'],
    ['content', '内容'],
    ['composition', '构图'],
    ['lighting', '光影']
  ];
  var hasDims = dimDefs.some(function (d) { return photo[d[0]] != null; });
  var dimsHtml = '';
  if (hasDims) {
    dimsHtml = '<section class="drawer-section"><div class="label">四维评分</div>' +
      '<div class="drawer-dims">' +
      dimDefs.map(function (d) {
        var v = photo[d[0]];
        return '<div class="drawer-dim">' +
          '<span class="drawer-dim-label">' + d[1] + '</span>' +
          '<span class="drawer-dim-value">' + (v != null ? Number(v).toFixed(1) : '—') + '</span>' +
        '</div>';
      }).join('') +
      '</div></section>';
  }
  var classDetailHtml = '';
  if (photo.classification || photo.class_reason) {
    var classLines = [];
    if (photo.classification) classLines.push('分类：' + escapeHtml(classLabel(photo.classification)));
    if (photo.class_reason) classLines.push('理由：' + escapeHtml(photo.class_reason));
    if (photo.pre_classification && photo.pre_classification !== photo.classification) {
      classLines.push('初分类：' + escapeHtml(classLabel(photo.pre_classification)));
    }
    classDetailHtml = '<section class="drawer-section"><div class="label">AI 分类</div><p>' +
      classLines.join('<br>') + '</p></section>';
  }
  var issuesText = photo.issues ? String(photo.issues).trim() : '';
  var issuesHtml = (issuesText && issuesText !== '无')
    ? '<section class="drawer-section"><div class="label">不足与问题</div><p>' + escapeHtml(issuesText) + '</p></section>'
    : '';

  var mediaHtml = photo.file_hash
    ? '<div class="drawer-media"><img src="/api/photo/thumb?hash=' +
        encodeURIComponent(photo.file_hash) + '&size=960" alt="" ' +
        'onerror="this.parentElement.classList.add(\'is-missing\'); this.remove();">' +
        '<span class="drawer-media-missing">图片无法加载</span></div>'
    : '<div class="drawer-media is-missing"><span class="drawer-media-missing">无缩略图</span></div>';

  body.innerHTML = mediaHtml +
    '<div class="drawer-score-row">' +
      '<h4 class="drawer-filename">' + escapeHtml(photo.file_name || '未命名照片') + '</h4>' +
      '<span class="score-badge ' + scoreClass + '">' + scoreText + '</span>' +
    '</div>' +
    (metaBits.length ? '<div class="drawer-meta">' + metaBits.join('') + '</div>' : '') +
    classDetailHtml + dimsHtml +
    '<section class="drawer-section"><div class="label">AI 描述</div><p>' +
      (photo.description ? escapeHtml(photo.description) : '<span class="drawer-empty">暂无描述</span>') +
    '</p></section>' +
    '<section class="drawer-section"><div class="label">标签</div><p>' +
      (photo.tags ? escapeHtml(photo.tags) : '<span class="drawer-empty">暂无标签</span>') +
    '</p></section>' +
    '<section class="drawer-section"><div class="label">亮点</div><p>' +
      (photo.highlights ? escapeHtml(photo.highlights) : '<span class="drawer-empty">暂无亮点</span>') +
    '</p></section>' + issuesHtml;

  overlay.classList.add('show');
  overlay.setAttribute('aria-hidden', 'false');
  document.body.style.overflow = 'hidden';
  var panel = document.getElementById('photo-drawer-panel');
  if (panel) panel.focus();
}

function closePhotoDrawer() {
  var overlay = document.getElementById('photo-drawer');
  if (!overlay || !overlay.classList.contains('show')) return;
  overlay.classList.remove('show');
  overlay.setAttribute('aria-hidden', 'true');
  document.body.style.overflow = '';
  var trigger = photoDrawerTrigger;
  photoDrawerTrigger = null;
  if (trigger && document.body.contains(trigger)) trigger.focus();
}

/* ---------- devices ---------- */

var DEFAULT_API_BASE = 'https://cloud.zectrix.com/open/v1/devices';
var deviceConfigs = [];

function loadDeviceManager() {
  return fetch('/api/devices')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      deviceConfigs = data.configs || [];
      renderDeviceList();
    })
    .catch(function (e) {
      var el = document.getElementById('device-list');
      if (el) el.innerHTML = '<div class="hint result-error">加载设备失败：' +
        escapeHtml(e.message || '') + '</div>';
    });
}

function renderDeviceList() {
  var container = document.getElementById('device-list');
  if (!container) return;
  container.textContent = '';

  if (!deviceConfigs.length) {
    container.innerHTML = '<div class="hint">暂无设备，点击右上角「添加设备」</div>';
    return;
  }

  deviceConfigs.forEach(function (d) {
    var ready = !!(d.device_mac && d.api_key);

    var row = document.createElement('div');
    row.className = 'device-card';

    var dot = document.createElement('span');
    dot.className = 'status-dot ' + (ready ? 'ok' : 'warn');
    dot.title = ready ? 'MAC 与 API Key 已配置' : '缺少 MAC 或 API Key';

    var main = document.createElement('div');
    main.className = 'device-main';

    var nameRow = document.createElement('div');
    nameRow.className = 'device-name';
    var name = document.createElement('span');
    name.textContent = d.name || '未命名';
    nameRow.appendChild(name);

    var modeBadge = document.createElement('span');
    modeBadge.className = 'badge badge-mode';
    modeBadge.textContent = d.bit_depth === 4 ? '16 灰阶' : '黑白';
    nameRow.appendChild(modeBadge);

    var meta = document.createElement('div');
    meta.className = 'device-meta';
    var mac = document.createElement('span');
    mac.textContent = 'MAC ' + (d.device_mac || '未配置');
    var page = document.createElement('span');
    page.textContent = '页面 ' + (d.page_id || 1);
    meta.appendChild(mac);
    meta.appendChild(page);

    main.appendChild(nameRow);
    main.appendChild(meta);

    var actions = document.createElement('div');
    actions.className = 'device-actions';

    var editBtn = document.createElement('button');
    editBtn.className = 'btn btn-ghost btn-sm';
    editBtn.innerHTML = '<svg class="ic"><use href="#i-edit"/></svg>编辑';
    editBtn.onclick = function () { openDeviceModal(d); };
    actions.appendChild(editBtn);

    var delBtn = document.createElement('button');
    delBtn.className = 'btn btn-danger btn-sm';
    delBtn.innerHTML = '<svg class="ic"><use href="#i-trash"/></svg>删除';
    delBtn.onclick = function () { deleteDevice(d.name); };
    actions.appendChild(delBtn);

    row.appendChild(dot);
    row.appendChild(main);
    row.appendChild(actions);
    container.appendChild(row);
  });
}

function openDeviceModal(device, prefill) {
  var isEdit = !!device;
  var p = prefill || {};
  document.getElementById('device-modal-title').textContent = isEdit ? '编辑设备' : '添加设备';
  document.getElementById('device-edit-original').value = isEdit ? (device.name || '') : '';
  document.getElementById('device-name').value = isEdit ? (device.name || '') : (p.name || '');
  document.getElementById('device-mac').value = isEdit ? (device.device_mac || '') : (p.device_mac || '');
  document.getElementById('device-api-key').value = isEdit ? (device.api_key || '') : (p.api_key || '');
  document.getElementById('device-api-base').value = isEdit
    ? (device.api_base || DEFAULT_API_BASE)
    : (p.api_base || DEFAULT_API_BASE);
  document.getElementById('device-page-id').value = isEdit ? (device.page_id || 1) : (p.page_id || 1);
  document.getElementById('device-dither').checked = isEdit
    ? (device.dither !== false)
    : (p.dither !== false);

  var depth = isEdit
    ? (device.bit_depth === 4 ? '4' : '1')
    : (p.bit_depth === 4 ? '4' : '1');
  document.getElementById('device-bit-depth').value = depth;

  document.getElementById('device-modal').classList.add('show');
}

function closeDeviceModal() {
  document.getElementById('device-modal').classList.remove('show');
}

function saveDevice() {
  var originalName = document.getElementById('device-edit-original').value;
  var name = document.getElementById('device-name').value.trim();
  if (!name) { showToast('请输入设备名称', 'error'); return; }

  var pageId = parseInt(document.getElementById('device-page-id').value, 10);
  if (!(pageId >= 1 && pageId <= 5)) {
    showToast('页面 ID 必须为 1-5 的整数', 'error');
    return;
  }

  var bitDepth = parseInt(document.getElementById('device-bit-depth').value, 10);
  if (bitDepth !== 1 && bitDepth !== 4) {
    showToast('显示模式无效', 'error');
    return;
  }

  var payload = {
    name: name,
    device_mac: document.getElementById('device-mac').value.trim(),
    api_key: document.getElementById('device-api-key').value.trim(),
    api_base: document.getElementById('device-api-base').value.trim() || DEFAULT_API_BASE,
    page_id: pageId,
    dither: document.getElementById('device-dither').checked,
    bit_depth: bitDepth
  };

  var isEdit = !!originalName;
  var url = isEdit ? '/api/devices/' + encodeURIComponent(originalName) : '/api/devices';
  var method = isEdit ? 'PUT' : 'POST';

  fetch(url, {
    method: method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  })
    .then(function (r) {
      return r.json().catch(function () {
        return { success: false, error: 'HTTP ' + r.status };
      });
    })
    .then(function (data) {
      if (data.success) {
        closeDeviceModal();
        showToast(data.message || (isEdit ? '设备已更新' : '设备已添加'));
        loadDeviceManager();
        loadDevices();
      } else {
        showToast(data.error || '保存失败', 'error');
      }
    })
    .catch(function (e) { showToast('保存失败：' + e.message, 'error'); });
}

function deleteDevice(name) {
  if (!confirm('确定删除设备「' + name + '」？')) return;
  fetch('/api/devices/' + encodeURIComponent(name), { method: 'DELETE' })
    .then(function (r) {
      return r.json().catch(function () {
        return { success: false, error: 'HTTP ' + r.status };
      });
    })
    .then(function (data) {
      if (data.success) {
        showToast(data.message || '设备已删除');
        loadDeviceManager();
        loadDevices();
      } else {
        showToast(data.error || '删除失败', 'error');
      }
    })
    .catch(function (e) { showToast('删除失败：' + e.message, 'error'); });
}

function openCloudModal() {
  document.getElementById('cloud-api-key').value = '';
  document.getElementById('cloud-api-base').value = DEFAULT_API_BASE;
  document.getElementById('cloud-device-list').innerHTML =
    '<div class="hint">输入 API Key 后点击「获取设备」</div>';
  document.getElementById('cloud-modal').classList.add('show');
}

function closeCloudModal() {
  document.getElementById('cloud-modal').classList.remove('show');
}

function fetchCloudDevices() {
  var apiKey = document.getElementById('cloud-api-key').value.trim();
  var apiBase = document.getElementById('cloud-api-base').value.trim() || DEFAULT_API_BASE;
  var listEl = document.getElementById('cloud-device-list');
  if (!apiKey) { showToast('请输入 API Key', 'error'); return; }

  listEl.innerHTML = '<div class="loading" style="padding:16px;">' +
    '<div class="spinner"></div>获取中...</div>';

  fetch('/api/devices/fetch-cloud', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ api_key: apiKey, api_base: apiBase })
  })
    .then(function (r) {
      return r.json().catch(function () {
        return { success: false, error: 'HTTP ' + r.status };
      });
    })
    .then(function (data) {
      if (!data.success) {
        listEl.innerHTML = '<div class="hint result-error">' +
          escapeHtml(data.error || '获取失败') + '</div>';
        showToast(data.error || '获取失败', 'error');
        return;
      }
      renderCloudDevices(data.devices || [], apiKey, apiBase);
    })
    .catch(function (e) {
      listEl.innerHTML = '<div class="hint result-error">获取失败：' +
        escapeHtml(e.message || '') + '</div>';
    });
}

function renderCloudDevices(devices, apiKey, apiBase) {
  var listEl = document.getElementById('cloud-device-list');
  if (!listEl) return;
  listEl.innerHTML = '';
  if (!devices.length) {
    listEl.innerHTML = '<div class="hint">该账号下没有设备</div>';
    return;
  }

  devices.forEach(function (item) {
    var deviceId = item.device_id || '';
    var alias = item.alias || deviceId || '未命名设备';
    var exists = deviceConfigs.some(function (d) {
      return (d.device_mac || '').trim().toLowerCase() === deviceId.trim().toLowerCase() &&
        deviceId.trim() !== '';
    });

    var row = document.createElement('div');
    row.className = 'model-item';

    var info = document.createElement('div');
    info.className = 'mi-info';
    var nameEl = document.createElement('div');
    nameEl.className = 'mi-name';
    nameEl.textContent = alias;
    var desc = document.createElement('div');
    desc.className = 'mi-desc';
    desc.textContent = deviceId + (item.board ? ' · ' + item.board : '');
    info.appendChild(nameEl);
    info.appendChild(desc);

    var act = document.createElement('div');
    act.className = 'mi-act';
    if (exists) {
      var state = document.createElement('span');
      state.className = 'mi-state ok';
      state.textContent = '已添加';
      act.appendChild(state);
    } else {
      var addBtn = document.createElement('button');
      addBtn.className = 'btn btn-primary btn-sm';
      addBtn.textContent = '添加';
      addBtn.onclick = function () {
        closeCloudModal();
        openDeviceModal(null, {
          name: alias,
          device_mac: deviceId,
          api_key: apiKey,
          api_base: apiBase,
          page_id: 1,
          dither: true,
          bit_depth: 1
        });
      };
      act.appendChild(addBtn);
    }

    row.appendChild(info);
    row.appendChild(act);
    listEl.appendChild(row);
  });
}

/* ---------- device selector ---------- */

function updatePushDeviceLabel(sel, label) {
  if (!label) return;
  var opt = sel && sel.options[sel.selectedIndex];
  label.textContent = opt && opt.value ? '→ ' + opt.text : '';
}

function loadDevices() {
  var pairs = [
    {
      sel: document.getElementById('push-device-select-dash'),
      label: document.getElementById('push-device-label-dash')
    },
    {
      sel: document.getElementById('push-device-select'),
      label: document.getElementById('push-device-label')
    }
  ].filter(function (pair) { return pair.sel; });

  fetch('/api/devices')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      var list = data.configs || [];
      var pushMode = data.push_mode === 'distinct' ? 'distinct' : 'same';
      var modeLabel = pushMode === 'distinct' ? '不同照片' : '相同照片';

      pairs.forEach(function (pair) {
        var sel = pair.sel;
        var label = pair.label;
        var previous = sel.value;
        sel.innerHTML = '';
        var hasAll = list.length >= 2;
        if (hasAll) {
          var allOpt = document.createElement('option');
          allOpt.value = '__all__';
          allOpt.textContent = '全部设备（' + list.length + ' 台，当前方式：' + modeLabel + '）';
          sel.appendChild(allOpt);
        }
        list.forEach(function (d) {
          var opt = document.createElement('option');
          opt.value = d.name;
          opt.textContent = d.name;
          sel.appendChild(opt);
        });
        if (!list.length) {
          sel.innerHTML = '<option value="">请先添加设备</option>';
        } else {
          var hasPrevious = previous && Array.from(sel.options).some(function (o) {
            return o.value === previous;
          });
          if (hasPrevious) {
            sel.value = previous;
          } else if (hasAll) {
            sel.value = '__all__';
          } else {
            sel.value = list[0].name;
          }
        }
        updatePushDeviceLabel(sel, label);
        if (!sel.dataset.deviceLabelBound) {
          sel.dataset.deviceLabelBound = '1';
          sel.addEventListener('change', function () {
            updatePushDeviceLabel(sel, label);
          });
        }
      });
    })
    .catch(function () {});
}

function runPushWithDevice(selectId, btn) {
  selectId = selectId || 'push-device-select-dash';
  var device = document.getElementById(selectId).value;
  if (!device) { showToast('请先选择推送设备', 'error'); return; }

  btn = btn || document.querySelector('#action-grid .btn-primary');
  var origHtml = btn ? btn.innerHTML : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '推送中...';
  }

  fetch('/api/action/push_push', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ device: device })
  })
    .then(function (r) { return r.json(); })
    .then(function (res) {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
      var resultDiv = document.getElementById('action-result');
      if (resultDiv) {
        resultDiv.style.display = 'block';
        resultDiv.innerHTML = '<div class="result-head">推送结果</div>' +
          '<div class="result-body">' + escapeHtml(JSON.stringify(res, null, 2)) + '</div>';
      }
      if (res.success) {
        showToast('推送任务已启动');
        showProgress(true);
        startProgressPolling();
      } else {
        showToast(res.error || '推送失败', 'error');
      }
    })
    .catch(function (e) {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
      showToast(e.message, 'error');
    });
}

/* ---------- pending count ---------- */

function refreshPendingCount() {
  fetch('/api/pending-count')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      var n = data.pending || 0;
      var el = document.getElementById('pending-badge');
      if (!el) return;
      if (n > 0) {
        el.textContent = ' | ' + n + ' 张待评分';
        el.style.display = 'inline';
      } else {
        el.style.display = 'none';
      }
    })
    .catch(function () {});
}

/* ---------- health ---------- */

function loadHealth() {
  fetch('/api/health')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      var d = data.data;
      var env = d.environment || {};

      var envType = env.in_docker ? 'Docker'
        : env.os === 'win32' ? 'Windows'
        : env.os === 'darwin' ? 'macOS' : 'Linux';
      document.getElementById('health-env-type').textContent = envType;
      document.getElementById('health-python-ver').textContent = env.python_version || '-';
      document.getElementById('health-cpu-count').textContent = (env.cpu_count || '-') + ' 核';
      document.getElementById('health-gpu').textContent =
        env.has_gpu ? (env.gpu_info || '可用') : '无 GPU';

      var items = [
        { key: 'config', label: '配置文件', icon: 'i-settings' },
        { key: 'python_deps', label: 'Python 依赖', icon: 'i-database' },
        { key: 'ollama', label: 'Ollama 服务', icon: 'i-zap' },
        { key: 'model', label: 'AI 模型', icon: 'i-target' },
        { key: 'photo_dir', label: '照片目录', icon: 'i-image' },
        { key: 'database', label: '数据库', icon: 'i-database' },
        { key: 'index', label: '照片索引', icon: 'i-file' }
      ];

      var container = document.getElementById('health-items');
      container.innerHTML = items.map(function (item) {
        var info = d[item.key] || {};
        var ok = !!info.ok;
        return '<div class="health-item">' +
          '<div class="health-icon"><svg class="ic"><use href="#' + item.icon + '"/></svg></div>' +
          '<div class="health-main">' +
            '<div class="health-title">' + item.label + '</div>' +
            '<div class="health-msg">' + escapeHtml(info.msg || '') + '</div>' +
            (info.missing && info.missing.length
              ? '<div class="health-missing">缺少: ' + escapeHtml(info.missing.join(', ')) + '</div>'
              : '') +
          '</div>' +
          '<span class="badge health-state ' + (ok ? 'ok' : 'fail') + '">' +
            (ok ? '正常' : '异常') + '</span>' +
        '</div>';
      }).join('');
    })
    .catch(function (e) {
      document.getElementById('health-items').innerHTML =
        '<div class="empty-state result-error">健康检查失败: ' + escapeHtml(e.message) + '</div>';
    });
}

function runHealthFix() {
  showToast('开始自动修复...');
  fetch('/api/health/fix', { method: 'POST' })
    .then(function (r) { return r.json(); })
    .then(function () {
      showToast('修复完成');
      loadHealth();
      loadDashboard();
    })
    .catch(function (e) { showToast('修复失败: ' + e.message, 'error'); });
}

/* ---------- scheduled tasks ---------- */

var availableActions = [];

function renderTaskList(tasks) {
  var container = document.getElementById('task-list-container');

  container.classList.toggle('task-list-filled', tasks.length > 0);

  if (tasks.length === 0) {
    container.innerHTML = '<div class="task-empty">暂无定时任务，点击右上角「新建任务」创建</div>';
    document.getElementById('scheduler-status').textContent = '暂无任务';
    return;
  }

  var enabled = tasks.filter(function (t) { return t.enabled; }).length;
  document.getElementById('scheduler-status').textContent =
    '共 ' + tasks.length + ' 个任务（' + enabled + ' 个活动）';

  container.innerHTML = tasks.map(function (t) {
    var icon = t.action_icon || '';
    var typeLabel = t.schedule_type === 'cron' ? 'cron: ' + t.cron
      : t.schedule_type === 'interval' ? '每 ' + Math.round(t.interval_seconds / 60) + ' 分钟'
      : t.schedule_type === 'once' ? '一次: ' + (t.run_at || '')
      : t.schedule_type;
    var nextRun = t.next_run ? new Date(t.next_run).toLocaleString('zh-CN') : '—';
    var lastRun = t.last_run ? new Date(t.last_run).toLocaleString('zh-CN') : '从未执行';
    var device = (!t.device || t.device === '__all__') ? '全部设备' : escapeHtml(t.device);

    return '<div class="task-item">' +
      '<div class="task-icon">' + icon + '</div>' +
      '<div class="task-body">' +
        '<div class="task-title">' + escapeHtml(t.name) +
          '<span class="chip">' + escapeHtml(t.action_label || '') + '</span></div>' +
        '<div class="task-desc">' +
          (t.description ? escapeHtml(t.description) : escapeHtml(t.action_label || '')) + '</div>' +
        '<div class="task-meta">' +
          '<span class="schedule-badge">' + escapeHtml(typeLabel) + '</span>' +
          '<span class="chip">下次 ' + escapeHtml(nextRun) + '</span>' +
          '<span class="chip">上次 ' + escapeHtml(lastRun) + '</span>' +
          '<span class="chip">设备 ' + device + '</span>' +
        '</div>' +
      '</div>' +
      '<div class="task-actions">' +
        '<button class="toggle ' + (t.enabled ? 'on' : '') + '" title="' +
          (t.enabled ? '点击禁用' : '点击启用') + '" onclick="toggleTask(\'' + t.id + '\', this)"></button>' +
        '<button class="btn btn-ghost btn-sm" onclick="editTask(\'' + t.id + '\')">编辑</button>' +
        '<button class="btn btn-danger btn-sm" onclick="deleteTask(\'' + t.id + '\')">删除</button>' +
      '</div>' +
    '</div>';
  }).join('');
}

function loadTasks(showSpinner) {
  if (showSpinner === undefined) showSpinner = true;
  var container = document.getElementById('task-list-container');
  if (showSpinner) {
    container.classList.remove('task-list-filled');
    container.innerHTML = '<div class="task-empty"><div class="loading" style="padding:0;">' +
      '<div class="spinner"></div>加载任务中...</div></div>';
  }

  return fetch('/api/tasks')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      availableActions = data.available_actions || [];
      renderTaskList(data.tasks || []);
    })
    .catch(function (e) {
      if (showSpinner) {
        container.innerHTML = '<div class="task-empty result-error">加载失败: ' +
          escapeHtml(e.message) + '</div>';
      }
    });
}

function refreshTasksQuietly() {
  fetch('/api/tasks')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      availableActions = data.available_actions || [];
      renderTaskList(data.tasks || []);
    })
    .catch(function () {});
}

function fillCron(expr) {
  document.getElementById('task-cron').value = expr;
}

function toggleScheduleFields() {
  var type = document.getElementById('task-schedule-type').value;
  document.getElementById('task-cron-group').style.display = type === 'cron' ? 'block' : 'none';
  document.getElementById('task-interval-group').style.display = type === 'interval' ? 'block' : 'none';
  document.getElementById('task-once-group').style.display = type === 'once' ? 'block' : 'none';
}

function toggleTaskDeviceField() {
  var action = document.getElementById('task-action').value;
  var group = document.getElementById('task-device-group');
  group.style.display = action === 'push_push' ? 'block' : 'none';
}

function openTaskModal(taskData) {
  var modal = document.getElementById('task-modal');
  var isEdit = !!taskData;

  document.getElementById('task-modal-title').textContent =
    isEdit ? '编辑定时任务' : '新建定时任务';
  document.getElementById('task-edit-id').value = taskData ? taskData.id : '';
  document.getElementById('task-name').value = taskData ? taskData.name : '';
  document.getElementById('task-desc').value = taskData ? (taskData.description || '') : '';

  var sel = document.getElementById('task-action');
  sel.innerHTML = availableActions.map(function (a) {
    return '<option value="' + a.id + '"' +
      (taskData && taskData.action === a.id ? ' selected' : '') + '>' +
      (a.icon || '') + ' ' + a.label + '</option>';
  }).join('');

  var st = taskData ? taskData.schedule_type : 'cron';
  document.getElementById('task-schedule-type').value = st;
  document.getElementById('task-cron').value = taskData ? (taskData.cron || '0 6 * * *') : '0 6 * * *';
  document.getElementById('task-interval').value = taskData ? (taskData.interval_seconds || 86400) : 86400;
  document.getElementById('task-run-at').value = taskData ? (taskData.run_at || '') : '';

  toggleScheduleFields();
  toggleTaskDeviceField();

  var devSel = document.getElementById('task-device');
  fetch('/api/devices').then(function (r) { return r.json(); }).then(function (d) {
    var list = d.configs || [];
    devSel.innerHTML = '';
    var allOpt = document.createElement('option');
    allOpt.value = '__all__';
    allOpt.textContent = '全部设备（按多设备推送方式）';
    devSel.appendChild(allOpt);
    list.forEach(function (dev) {
      var opt = document.createElement('option');
      opt.value = dev.name;
      opt.textContent = dev.name;
      devSel.appendChild(opt);
    });
    var want = (taskData && taskData.device) ? taskData.device : '__all__';
    if (want && want !== '__all__' && list.some(function (dev) { return dev.name === want; })) {
      devSel.value = want;
    } else {
      devSel.value = '__all__';
    }
  }).catch(function () {});

  modal.classList.add('show');
}

function closeTaskModal() {
  document.getElementById('task-modal').classList.remove('show');
}

function saveTask() {
  var editId = document.getElementById('task-edit-id').value;
  var data = {
    name: document.getElementById('task-name').value || '未命名任务',
    description: document.getElementById('task-desc').value,
    action: document.getElementById('task-action').value,
    schedule_type: document.getElementById('task-schedule-type').value,
    cron: document.getElementById('task-cron').value,
    interval_seconds: parseInt(document.getElementById('task-interval').value) || 86400,
    run_at: document.getElementById('task-run-at').value,
    device: document.getElementById('task-device').value || ''
  };

  if (!data.name) { showToast('请输入任务名称', 'error'); return; }

  var method = editId ? 'PUT' : 'POST';
  var url = editId ? '/api/tasks/' + editId : '/api/tasks';

  fetch(url, {
    method: method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data)
  })
    .then(function (r) { return r.json(); })
    .then(function (res) {
      if (res.success) {
        showToast(editId ? '任务已更新' : '任务已创建');
        closeTaskModal();
        loadTasks();
      } else {
        showToast(res.error || '保存失败', 'error');
      }
    })
    .catch(function (e) { showToast(e.message, 'error'); });
}

function editTask(taskId) {
  fetch('/api/tasks')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      var task = (data.tasks || []).find(function (t) { return t.id === taskId; });
      if (task) openTaskModal(task);
      else showToast('任务不存在', 'error');
    });
}

function deleteTask(taskId) {
  if (!confirm('确定删除此定时任务？')) return;
  fetch('/api/tasks/' + taskId, { method: 'DELETE' })
    .then(function (r) { return r.json(); })
    .then(function (res) {
      if (res.success) {
        showToast('任务已删除');
        loadTasks();
      } else {
        showToast(res.error || '删除失败', 'error');
      }
    });
}

function toggleTask(taskId, toggleEl) {
  var wasOn = toggleEl.classList.contains('on');
  toggleEl.classList.toggle('on');
  toggleEl.title = wasOn ? '点击启用' : '点击禁用';

  fetch('/api/tasks/' + taskId + '/toggle', { method: 'POST' })
    .then(function (r) { return r.json(); })
    .then(function (res) {
      if (res.success) {
        showToast(res.enabled ? '任务已启用' : '任务已禁用');
        refreshTasksQuietly();
      } else {
        toggleEl.classList.toggle('on');
        toggleEl.title = wasOn ? '点击禁用' : '点击启用';
        showToast(res.error || '操作失败', 'error');
      }
    })
    .catch(function () {
      toggleEl.classList.toggle('on');
      toggleEl.title = wasOn ? '点击禁用' : '点击启用';
      showToast('网络错误，操作未生效', 'error');
    });
}

/* ---------- setup wizard ---------- */

var setupState = {
  step: 1,
  envConfig: {},
  ollamaRunning: false,
  ollamaModels: []
};

function setupUpdateUI() {
  var step = setupState.step;

  document.querySelectorAll('.setup-step').forEach(function (el, i) {
    el.classList.remove('active', 'done');
    if (i + 1 === step) el.classList.add('active');
    else if (i + 1 < step) el.classList.add('done');
  });

  document.querySelectorAll('.setup-content').forEach(function (el, i) {
    var active = (i + 1 === step);
    el.classList.toggle('active', active);
    el.style.display = active ? 'block' : 'none';
  });

  document.getElementById('setup-prev-btn').disabled = (step === 1);
  var nextBtn = document.getElementById('setup-next-btn');
  if (step === 4) {
    nextBtn.textContent = '一键初始化';
    nextBtn.className = 'btn btn-primary btn-next';
    nextBtn.style.flex = '2';
  } else {
    nextBtn.textContent = '下一步';
    nextBtn.className = 'btn btn-primary btn-next';
    nextBtn.style.flex = '2';
  }

  if (step === 4) updateSetupSummary();
}

function setupNext() {
  var step = setupState.step;

  if (step === 1) {
    var photoDir = document.getElementById('setup-photo-dir').value.trim();
    if (!photoDir) {
      showToast('请输入照片目录路径', 'error');
      return;
    }
  }

  if (step < 4) {
    setupState.step = step + 1;
    setupUpdateUI();
    if (setupState.step === 2) setupLoadModels();
  } else {
    setupApply();
  }
}

function setupPrev() {
  if (setupState.step > 1) {
    setupState.step--;
    setupUpdateUI();
  }
}

function useEnvPhotoDir() {
  document.getElementById('setup-photo-dir').value = setupState.envConfig.photo_dir || '';
  var hint = document.getElementById('setup-photo-hint');
  hint.textContent = '已使用环境变量值';
  hint.style.color = 'var(--green)';
}

function useEnvOllamaUrl() {
  document.getElementById('setup-ollama-url').value = setupState.envConfig.ollama_url || '';
}

function useEnvModel() {
  var model = setupState.envConfig.ollama_model;
  var sel = document.getElementById('setup-ollama-model');
  var opt = Array.from(sel.options).find(function (o) { return o.value === model; });
  if (opt) opt.selected = true;
}

function useEnvPushConfig() {
  document.getElementById('setup-device-mac').value = setupState.envConfig.device_mac || '';
  document.getElementById('setup-api-key').value = setupState.envConfig.api_key || '';
}

function setupAutoDetect() {
  var hint = document.getElementById('setup-photo-hint');
  hint.textContent = '检测中...';
  hint.style.color = 'var(--text-2)';

  fetch('/api/setup/status')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      if (data.detected_photo_dir) {
        document.getElementById('setup-photo-dir').value = data.detected_photo_dir;
        hint.textContent = '已检测到: ' + data.detected_photo_dir;
        hint.style.color = 'var(--green)';
      } else {
        hint.textContent = '未检测到照片目录，请手动输入';
        hint.style.color = 'var(--yellow)';
      }
    })
    .catch(function () {
      hint.textContent = '检测失败，请手动输入';
      hint.style.color = 'var(--red)';
    });
}

function setupLoadModels() {
  var url = document.getElementById('setup-ollama-url').value.trim();
  var sel = document.getElementById('setup-ollama-model');
  var status = document.getElementById('setup-ollama-status');

  if (!url) {
    sel.innerHTML = '<option value="">请先输入 Ollama 地址</option>';
    return;
  }

  sel.innerHTML = '<option value="">加载中...</option>';
  sel.disabled = true;
  status.textContent = '连接中...';
  status.style.color = 'var(--text-2)';

  fetch('/api/models')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      var models = data.models || [];
      setupState.ollamaModels = models;
      if (models.length === 0) {
        sel.innerHTML = '<option value="">无可用模型</option>';
        status.textContent = '未发现模型，初始化完成后系统会自动拉取（首次需几分钟）';
        status.style.color = 'var(--yellow)';
      } else {
        var list = models.slice();
        var want = setupState.envConfig.ollama_model || data.current || '';
        if (want && list.indexOf(want) === -1) list.push(want);
        sel.innerHTML = list.map(function (m) {
          var missing = models.indexOf(m) !== -1 ? '' : '（未安装）';
          return '<option value="' + m + '"' + (m === want ? ' selected' : '') + '>' +
            m + missing + '</option>';
        }).join('');
        status.textContent = '已连接，发现 ' + models.length + ' 个模型';
        status.style.color = 'var(--green)';
      }
      sel.disabled = false;
    })
    .catch(function () {
      sel.innerHTML = '<option value="">连接失败</option>';
      sel.disabled = false;
      status.textContent = '无法连接 Ollama 服务';
      status.style.color = 'var(--red)';
    });
}

function updateSetupSummary() {
  var photoDir = document.getElementById('setup-photo-dir').value || '未配置';
  var ollamaUrl = document.getElementById('setup-ollama-url').value || '未配置';
  var ollamaModel = document.getElementById('setup-ollama-model').value || '未选择';
  var deviceMac = document.getElementById('setup-device-mac').value || '未配置';
  var buildIndex = document.getElementById('setup-build-index').checked;
  var createTasks = document.getElementById('setup-create-tasks').checked;

  document.getElementById('setup-summary').innerHTML =
    '<div class="setup-summary-grid">' +
      '<div class="k">照片目录</div><div>' + escapeHtml(photoDir) + '</div>' +
      '<div class="k">Ollama</div><div>' + escapeHtml(ollamaUrl) + '</div>' +
      '<div class="k">AI 模型</div><div>' + escapeHtml(ollamaModel) + '</div>' +
      '<div class="k">设备 MAC</div><div>' +
        (deviceMac ? escapeHtml(deviceMac.slice(0, 14)) + '...' : '未配置') + '</div>' +
    '</div>' +
    '<div class="setup-summary-foot">' +
      '<div>' + (buildIndex ? '已勾选' : '未勾选') + '：建立照片索引</div>' +
      '<div style="margin-top:4px;">' + (createTasks ? '已勾选' : '未勾选') +
        '：创建定时任务（每日评分 + 推送）</div>' +
    '</div>';
}

function setupApply() {
  var btn = document.getElementById('setup-next-btn');
  var prevBtn = document.getElementById('setup-prev-btn');
  btn.disabled = true;
  prevBtn.disabled = true;
  btn.textContent = '初始化中...';

  var data = {
    photo_dir: document.getElementById('setup-photo-dir').value,
    ollama_url: document.getElementById('setup-ollama-url').value,
    ollama_model: document.getElementById('setup-ollama-model').value,
    device_mac: document.getElementById('setup-device-mac').value,
    api_key: document.getElementById('setup-api-key').value,
    build_index: document.getElementById('setup-build-index').checked,
    create_tasks: document.getElementById('setup-create-tasks').checked
  };

  fetch('/api/setup/apply', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data)
  })
    .then(function (r) { return r.json(); })
    .then(function (resp) {
      if (resp.success) {
        btn.textContent = '初始化完成';
        btn.style.background = 'var(--green)';
        showToast('初始化成功，即将刷新页面...');
        setTimeout(function () {
          document.getElementById('setup-overlay').style.display = 'none';
          location.reload();
        }, 2000);
      } else {
        btn.disabled = false;
        prevBtn.disabled = false;
        btn.textContent = '一键初始化';
        var errors = document.getElementById('setup-errors');
        errors.style.display = 'block';
        errors.textContent = resp.error || '初始化失败';
      }
    })
    .catch(function (e) {
      btn.disabled = false;
      prevBtn.disabled = false;
      btn.textContent = '一键初始化';
      var errors = document.getElementById('setup-errors');
      errors.style.display = 'block';
      errors.textContent = e.message;
    });
}

function checkSetupNeeded() {
  fetch('/api/setup/status')
    .then(function (r) { return r.json(); })
    .then(function (data) {
      if (!data.need_setup) return;

      document.getElementById('setup-overlay').style.display = 'block';
      setupState.envConfig = data.env_config || {};
      setupState.ollamaRunning = data.ollama_running || false;

      var env = data.env_config || {};

      if (env.photo_dir) {
        document.getElementById('setup-env-photo').style.display = 'flex';
        document.getElementById('setup-env-photo-val').textContent = env.photo_dir;
        document.getElementById('setup-photo-dir').value = env.photo_dir;
        var hint = document.getElementById('setup-photo-hint');
        hint.textContent = '已从环境变量读取';
        hint.style.color = 'var(--green)';
      } else if (data.detected_photo_dir) {
        document.getElementById('setup-photo-dir').value = data.detected_photo_dir;
        var hint2 = document.getElementById('setup-photo-hint');
        hint2.textContent = '已自动检测: ' + data.detected_photo_dir;
        hint2.style.color = 'var(--green)';
      } else {
        document.getElementById('setup-photo-hint').textContent = '请输入照片目录路径';
      }

      if (env.ollama_url) {
        document.getElementById('setup-env-ollama').style.display = 'flex';
        document.getElementById('setup-env-ollama-val').textContent = env.ollama_url;
        document.getElementById('setup-ollama-url').value = env.ollama_url;
      }
      if (env.ollama_model) {
        document.getElementById('setup-env-model').style.display = 'flex';
        document.getElementById('setup-env-model-val').textContent = env.ollama_model;
      }

      if (env.api_key || env.device_mac) {
        document.getElementById('setup-env-push').style.display = 'flex';
        if (env.device_mac) document.getElementById('setup-device-mac').value = env.device_mac;
        if (env.api_key) document.getElementById('setup-api-key').value = env.api_key;
      }

      setupUpdateUI();
    })
    .catch(function () {});
}

/* ---------- modal dismiss ---------- */

function initModalDismissHandlers() {
  var overlays = [
    { id: 'photo-drawer', close: closePhotoDrawer },
    { id: 'rescan-modal', close: closeRescanModal },
    { id: 'device-modal', close: closeDeviceModal },
    { id: 'cloud-modal', close: closeCloudModal },
    { id: 'task-modal', close: closeTaskModal }
  ];

  overlays.forEach(function (item) {
    var overlay = document.getElementById(item.id);
    if (!overlay) return;
    overlay.addEventListener('click', function (e) {
      if (e.target === overlay) item.close();
    });
  });

  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' && e.key !== 'Esc') return;
    var closedModal = false;
    overlays.forEach(function (item) {
      var overlay = document.getElementById(item.id);
      if (overlay && overlay.classList.contains('show')) {
        item.close();
        closedModal = true;
      }
    });
    var sidebar = document.getElementById('sidebar');
    if (sidebar && sidebar.classList.contains('open')) {
      toggleMenu(false);
    }
    if (closedModal) e.preventDefault();
  });
}

/* ---------- boot ---------- */

document.addEventListener('DOMContentLoaded', function () {
  applyTheme(document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light');
  bindConfigDirtyTracking();
  initModalDismissHandlers();

  checkSetupNeeded();
  loadDashboard();
  loadConfig();
  loadTasks();
  loadTodayPush();
  refreshPendingCount();
  loadDevices();

  setInterval(loadDashboard, 30000);
  setInterval(loadTodayPush, 60000);

  fetch('/api/progress').then(function (r) { return r.json(); }).then(function (d) {
    if (d.running) {
      showProgress(true);
      startProgressPolling();
    }
  }).catch(function () {});
});
