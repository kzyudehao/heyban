/* Heyban 多平台适配模块
 * 依赖：output/platform-rules.js（window.HB_PLATFORM_RULES，由 build_pack.py 生成）
 * 用法：HBAdapter.mount(container, pack, {esc, copy, toast})
 * 零依赖、file:// 可用；缺规则文件时用内置兜底，缺 platforms 字段时用规则引擎速改。
 */
(function () {
  'use strict';

  var ORDER = ['xhs', 'bilibili', 'douyin', 'zhihu'];
  var LABEL = { xhs: '小红书', bilibili: 'B站', douyin: '抖音', zhihu: '知乎' };
  var ICON = { xhs: '红', bilibili: 'B', douyin: '抖', zhihu: '知' };
  var COLOR = { xhs: '#FF2442', bilibili: '#FB7299', douyin: '#161823', zhihu: '#056DE8' };
  var SOFT = { xhs: '#FFF1F3', bilibili: '#FFF0F6', douyin: '#EEF0F5', zhihu: '#EDF5FF' };
  var STORE = 'heyban_pf_v1_';
  var KEY_STORE = 'heyban_pf_key_v1';

  var PROVIDERS = {
    deepseek: { name: 'DeepSeek', url: 'https://api.deepseek.com/chat/completions', model: 'deepseek-chat' },
    zhipu: { name: '智谱 GLM', url: 'https://open.bigmodel.cn/api/paas/v4/chat/completions', model: 'glm-4-flash' },
    qwen: { name: '通义千问', url: 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions', model: 'qwen-plus' }
  };

  /* platform-rules.js 缺失时的最小兜底，保证工作台永远能用 */
  var FALLBACK = {
    common: { hard_rules: ['不得编造功能、不得夸大效果、不得写硬广句', '产品只在「我怎么做」里出现 1 次', '保留四段内核与不带产品也能用的方法'] },
    platforms: {
      xhs: { name: '小红书', style: '真诚种草 · 第一人称 · 分点干货', duration: '扫读约 1 分钟', publish: '15:00-16:00' },
      bilibili: { name: 'B站', style: '有深度有梗 · 开头 / 正片 / 结尾', duration: '4-6 分钟', publish: '17:00-20:00', structure: ['【开头】', '【正片 Part 1-3】', '【结尾】'] },
      douyin: { name: '抖音', style: '短平快 · 前 3 秒强钩子 · 短句', duration: '30-45 秒', publish: '15:00' },
      zhihu: { name: '知乎', style: '理性克制 · 先结论再论证 · 反营销', duration: '阅读约 3 分钟', publish: '16:00-18:00' }
    }
  };

  var S = { mount: null, pack: null, rules: null, pid: 'xhs', variant: 0, helpers: {}, busy: false, showKey: false };

  function esc(x) { return S.helpers.esc ? S.helpers.esc(x) : String(x == null ? '' : x); }
  function toast(x) { if (S.helpers.toast) S.helpers.toast(x); }
  function copy(text, label) { if (S.helpers.copy) S.helpers.copy(text, label); }
  function rules() { return S.rules || FALLBACK; }
  function pr(pid) { return (rules().platforms || {})[pid] || {}; }
  function key(pid) { return STORE + (S.pack && S.pack.date) + '_' + pid; }

  function loadOverride(pid) {
    try { return JSON.parse(localStorage.getItem(key(pid)) || 'null'); } catch (e) { return null; }
  }
  function saveOverride(pid, obj) {
    try { localStorage.setItem(key(pid), JSON.stringify(obj)); } catch (e) { /* 隐私模式忽略 */ }
  }

  /* ---------------------------------------------------------- 素材解析 */
  function paras(body) {
    return String(body || '').split(/\n\s*[—–]\s*\n|\n{2,}/)
      .map(function (s) { return s.trim(); }).filter(Boolean);
  }
  function sents(text) {
    return (String(text || '').replace(/\n/g, '').match(/[^。！？；!?]+[。！？；!?]?/g) || [])
      .map(function (s) { return s.trim(); }).filter(Boolean);
  }
  function firstSentence(text, n) { return sents(text).slice(0, n || 1).join(''); }
  function shortLines(text, max) {
    max = max || 18;
    var out = [];
    sents(text).forEach(function (s) {
      var parts = s.split(/([^，,、：:]*[，,、：:])/).filter(Boolean);
      var buf = '';
      parts.concat(['']).forEach(function (part) {
        if ((buf + part).length <= max) { buf += part; return; }
        if (buf.trim()) out.push(buf.trim());
        if (part.length > max) {
          while (part.length > max) { out.push(part.slice(0, max)); part = part.slice(max); }
        }
        buf = part;
      });
      if (buf.trim()) out.push(buf.trim());
    });
    return out.filter(Boolean);
  }
  function pickPara(list, re, fallbackIdx) {
    for (var i = 0; i < list.length; i++) if (re.test(list[i])) return list[i];
    return list[fallbackIdx] || '';
  }

  /* ---------------------------------------------------------- 规则速改引擎
   * 用于历史内容包缺少 platforms 字段时。产出的是可直接改的草稿，
   * 界面会明确标注「规则速改版」，不冒充 AI 成稿。
   */
  function ruleAdapt(pack, pid) {
    var m = pack.main || {}, ps = paras(m.body), q = m.discussion || '大家平时用什么工具管任务？';
    var pain = ps.slice(0, 2).join('\n') || m.body || '';
    var view = pickPara(ps, /不是|问题|才反应|其实|真正|等于|关键/, 2);
    var action = pickPara(ps, /Heyban|看板|挪进|摊到|撕了|分一遍/, 3);
    var uplift = pickPara(ps.slice().reverse(), /工具|不用|本子|白板|便签|脑子是用来|第一步|分钟/, 0);
    var title = m.title || '';
    var notes = [
      '· 这一版由工作台规则引擎从当日小红书主稿速改而来（该内容包未预置平台成稿），是可直接修改的草稿。',
      '· 已按平台结构重排四段内核；产品名、示例数据与软植入次数沿用主稿，未新增任何功能描述。',
      '· 想要更贴合平台语气的成品，可在内容工厂配置 API Key 后用「AI 精修」，或让每日自动化补写 platforms 字段。'
    ];

    if (pid === 'douyin') {
      var lines = shortLines(firstSentence(pain, 2), 18).slice(0, 4);
      lines = lines.concat(['', '不是自制力差，', '是任务太大，', '不知道第一步干嘛。', '']);
      lines = lines.concat(shortLines(action, 18).slice(0, 6));
      lines = lines.concat(['', '管用的不是工具，', '是把第一步切到5分钟，', '再定个更早的截止时间。', '',
        '本子、白板都行，', '不用工具也能做。', '', shortLines(q, 18)[0] || '你待办里躺最久的是哪件？', '评论区说说，先收藏。']);
      return {
        title: title.replace(/[？?].*$/, '') + '？一个动作就够',
        body: lines.join('\n'), notes: notes,
        meta: { duration: '30-45 秒', publish: '15:00', topics: (m.tags || []).slice(0, 4) },
        _source: 'rule'
      };
    }

    if (pid === 'bilibili') {
      var body = [
        '【开头 0:00-0:30】',
        '（先抛问题）"' + (sents(view)[0] || '这事儿到底卡在哪？') + '"',
        '（自曝现场）' + firstSentence(pain, 2),
        '',
        '【正片 Part 1｜先把问题说清楚】',
        view,
        '',
        '【正片 Part 2｜我后来怎么做，完整演示一遍】',
        action,
        '（画面：真实看板截图，四列排开；再切到一张卡片详情，看我补了哪两样）',
        '',
        '【正片 Part 3｜到底是哪一步起作用】',
        uplift,
        '说句实在的，起作用的不在工具本身，在我给每件事补上了「第一步」和一个更早的截止时间。换成纸、白板、备忘录都成立。',
        '',
        '【结尾】',
        '一句话收住：别让任务住在脑子里。',
        '如果这期帮你少熬一个夜，三连就是最好的催更；下期想看什么，评论区点菜～'
      ].join('\n');
      return {
        title: '聊聊：' + title.replace(/[？?]/g, '') + '（一次实测）',
        body: body, notes: notes,
        meta: { duration: '4-6 分钟', publish: '17:00-20:00', topics: ['效率工具', '打工人', '时间管理'] },
        _source: 'rule'
      };
    }

    if (pid === 'zhihu') {
      var zbody = [
        '先给结论：多数「任务堆到最后一刻」不是自制力问题，而是任务颗粒度和状态可见性的问题。下面按现象、原因、做法和边界拆开说。',
        '',
        '一、现象：一个可复现的场景',
        pain,
        '',
        '二、原因分析',
        '第一，笼统的待办没有入口。一个写着大任务名的条目，大脑找不到第一步，就会本能延后处理。',
        '第二，状态没有被集中记录。任务散在便利贴、群聊、备忘录和脑子里，被追问时只能临时拼凑，空白的那几秒其实是检索失败。',
        view,
        '',
        '三、我试过的做法与边界',
        action,
        uplift,
        '边界要说清楚：这套做法解决的是「启动难」和「进度说不清」，不解决任务总量本身。个人使用纸笔就够；需要多人同步与留痕时，共享看板才有优势。',
        '',
        '四、两个常见误区',
        '「换个工具就能治拖延」：工具只让任务可见，不替你决定第一步写什么。',
        '「还是不够自律」：把结构问题归到人格上，除了增加愧疚感没有别的产出。',
        '',
        '小结：把任务切到 5 分钟能启动，给每步一个更早的截止时间，剩下的交给执行。工具只是载体。',
        '',
        '如果你也遇到类似情况，欢迎在评论区说说你是怎么拆解第一步的。'
      ].join('\n');
      return {
        title: '为什么' + title.replace(/^[《》]/g, '').replace(/[？?].*$/, '') + '？',
        body: zbody, notes: notes,
        meta: { duration: '阅读约 3 分钟', publish: '16:00-18:00', topics: ['时间管理', '职场效率', '任务管理'] },
        _source: 'rule'
      };
    }
    return null;
  }

  /* ---------------------------------------------------------- 取成稿 */
  function get(pid) {
    var p = S.pack, m = p.main || {}, r = pr(pid);
    var data;
    if (pid === 'xhs') {
      data = {
        title: m.title || '', body: m.body || '',
        notes: ['· 原始主稿，按「痛点场景 → 观点 → 我怎么做（软植入）→ 把方法还给读者」四段写成。',
          '· 标题含具体数字或人群标签，话题标签 6-10 个；发布窗口 15:00-16:00。'],
        meta: { duration: '扫读约 1 分钟', publish: (p.publish || {}).xhs_time || '15:00-16:00', topics: m.tags || [] },
        _source: 'original'
      };
    } else {
      var src = (p.platforms || {})[pid];
      data = src ? JSON.parse(JSON.stringify(src)) : ruleAdapt(p, pid);
      if (!data) return null;
      data._source = src ? 'curated' : 'rule';
      if (!data.meta) data.meta = {};
      if (!data.meta.duration) data.meta.duration = r.duration || '';
      if (!data.meta.publish) data.meta.publish = r.publish || '';
      if (!data.meta.topics) data.meta.topics = r.hashtags ? [r.hashtags] : [];
    }
    var ov = loadOverride(pid);
    if (ov && ov.title != null && ov.body != null) {
      data.title = ov.title; data.body = ov.body;
      if (ov.notes) data.notes = ov.notes;
      data._source = ov.source || 'ai';
    }
    return data;
  }

  /* ---------------------------------------------------------- 标题变体 */
  function titleVariants(pid, title) {
    var clean = String(title || '').replace(/[《》]/g, '');
    var nums = clean.match(/\d+[^，。！？\s]{0,3}/);
    var stem = clean.replace(/[？?].*$/, '');
    var v = [clean];
    if (pid === 'bilibili') {
      v.push('实测｜' + stem + '，我把过程全拆了一遍');
      v.push('聊聊' + stem + '：问题到底出在哪');
    } else if (pid === 'douyin') {
      v.push('别硬扛了：' + (nums ? nums[0] : '一个动作') + '就能启动');
      v.push(stem.slice(0, 14) + '？先看这一步');
    } else if (pid === 'zhihu') {
      v.push('如何理解' + stem + '这件事？');
      v.push('关于' + stem + '，一个可复现的解释');
    } else {
      v.push(stem + '（附我的看板）');
      v.push('打工人亲历：' + stem);
    }
    return v;
  }

  function currentTitle(data) {
    var vs = titleVariants(S.pid, data.title);
    return vs[S.variant % vs.length];
  }

  /* ---------------------------------------------------------- AI 精修 */
  function aiConfig() {
    // 优先用本页配置的 Key；没有则复用「一人公司内容工厂」的配置（同源时可用）
    try {
      var own = JSON.parse(localStorage.getItem(KEY_STORE) || 'null');
      if (own && PROVIDERS[own.provider] && own.apiKey && own.apiKey.trim()) return own;
    } catch (e) { /* ignore */ }
    try {
      var c = JSON.parse(localStorage.getItem('heyban_content_studio_v1') || 'null');
      if (c && PROVIDERS[c.provider] && c.apiKey && c.apiKey.trim()) return c;
    } catch (e) { /* ignore */ }
    return null;
  }
  function saveKey(provider, apiKey) {
    var obj = { provider: provider, apiKey: apiKey.trim(), model: '' };
    try {
      localStorage.setItem(KEY_STORE, JSON.stringify(obj));
      // 同源时顺手同步给内容工厂，两个工具共用一把 Key
      if (!localStorage.getItem('heyban_content_studio_v1'))
        localStorage.setItem('heyban_content_studio_v1', JSON.stringify(obj));
    } catch (e) { /* ignore */ }
  }
  function sysPrompt(pid) {
    var r = rules(), p = pr(pid);
    return [
      '你是资深多平台内容编导。把给定的小红书主稿，改写成可直接发布的' + p.name + '成品内容。输出成品本身，不要写方案、不要解释思路、不要复述要求。',
      '平台调性：' + (p.style || ''),
      '结构：' + (p.structure || []).join(' → '),
      '篇幅：' + (p.length || '') + '，' + (p.duration || ''),
      '写法：' + (p.body_rules || []).join('；'),
      '标题：' + (p.title_rules || []).join('；'),
      '收尾：' + (p.cta || ''),
      '禁忌：' + (p.taboo || []).join('；'),
      '通用铁律：' + (r.common.hard_rules || []).join('；'),
      '只输出一个 JSON 对象，字段：{"title":"成品标题","body":"成品正文/脚本，用换行分段","notes":["· 改编说明1","· 改编说明2"]}'
    ].join('\n');
  }
  async function aiRefine() {
    var c = aiConfig();
    if (!c) { toast('请先在「内容工厂」里配置 API Key'); return; }
    if (S.busy) return;
    S.busy = true; render();
    var pid = S.pid, data = get(pid), m = S.pack.main || {};
    var usr = '【原标题】' + m.title + '\n\n【小红书原文】\n' + m.body +
      '\n\n【当前' + LABEL[pid] + '草稿】\n标题：' + data.title + '\n正文：\n' + data.body +
      '\n\n请按平台调性重写成成品，保持同一选题与四段内核，不要新增产品功能或效果承诺。';
    var ctrl = new AbortController(), timer = setTimeout(function () { ctrl.abort(); }, 60000);
    try {
      var res = await fetch(PROVIDERS[c.provider].url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + c.apiKey.trim() },
        body: JSON.stringify({
          model: (c.model || '').trim() || PROVIDERS[c.provider].model,
          messages: [{ role: 'system', content: sysPrompt(pid) }, { role: 'user', content: usr }],
          temperature: 0.85
        }),
        signal: ctrl.signal
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      var j = await res.json();
      var txt = ((j.choices || [])[0] || {}).message?.content || '';
      txt = txt.replace(/^```(?:json)?\s*|\s*```$/g, '').trim();
      var obj = JSON.parse(txt);
      if (!obj.title || !obj.body) throw new Error('返回缺少 title/body');
      saveOverride(pid, { title: obj.title, body: obj.body, notes: obj.notes, source: 'ai' });
      S.variant = 0;
      toast(LABEL[pid] + ' 版已 AI 精修');
    } catch (e) {
      toast('AI 精修失败：' + (e.name === 'AbortError' ? '请求超时' : (e.message || '请检查 Key / 网络 / 跨域')));
    } finally {
      clearTimeout(timer); S.busy = false; render();
    }
  }

  /* ---------------------------------------------------------- 复制 */
  function fullText(data) {
    return '【标题】\n' + currentTitle(data) + '\n\n【正文 / 脚本】\n' + data.body +
      '\n\n【话题】\n' + (data.meta.topics || []).join(' ') +
      '\n\n【改编说明】\n' + (data.notes || []).join('\n');
  }
  function copyAll() {
    var out = [S.pack.date + ' · 多平台适配文案（同一选题，四种叙述方式）', ''];
    ORDER.forEach(function (pid) {
      var d = get(pid); if (!d) return;
      out.push('========== ' + LABEL[pid] + ' ==========', '', '【标题】' + (pid === S.pid ? currentTitle(d) : d.title),
        '', d.body, '', '【话题】' + (d.meta.topics || []).join(' '), '', '');
    });
    copy(out.join('\n'), '全部四平台文案');
  }

  /* ---------------------------------------------------------- 渲染 */
  function render() {
    if (!S.mount || !S.pack) return;
    var p = S.pack, pid = S.pid, r = pr(pid), d = get(pid);
    if (!d) { S.mount.innerHTML = '<div class="card-b note">暂无适配内容</div>'; return; }
    var c = COLOR[pid], soft = SOFT[pid], ai = aiConfig();
    var srcTag = d._source === 'original' ? '原始主稿'
      : d._source === 'curated' ? '每日自动化成稿'
        : d._source === 'ai' ? 'AI 精修版 · 已本地保存'
          : d._source === 'edited' ? '本地微调版 · 已保存' : '规则速改版 · 草稿';
    var srcCls = d._source === 'rule' ? ' style="color:#9A6B00"' : '';
    var meta = d.meta || {};
    var topics = (meta.topics || []).map(function (t) {
      return '<span class="pf-topic" style="color:' + c + ';border-color:' + c + '33;background:' + soft + '">' + esc(t) + '</span>';
    }).join('');
    var info = [meta.duration, meta.publish ? '建议 ' + meta.publish : '',
      String(d.body || '').replace(/\s/g, '').length + ' 字'].filter(Boolean);

    S.mount.innerHTML =
      '<div class="pf-tabs">' + ORDER.map(function (k) {
        return '<button class="pf-tab' + (k === pid ? ' on' : '') + '" data-pid="' + k + '"' +
          (k === pid ? ' style="color:' + COLOR[k] + '"' : '') + '>' +
          '<span class="ico"' + (k === pid ? ' style="background:' + COLOR[k] + ';border-color:' + COLOR[k] + ';color:#fff"' : '') + '>' + ICON[k] + '</span>' +
          LABEL[k] + '</button>';
      }).join('') + '</div>' +

      '<div class="pf-head" style="background:' + soft + ';border-color:' + c + '33">' +
      '<div><div class="pname" style="color:' + c + '">' + LABEL[pid] + ' · ' + esc(r.style || '') + '</div>' +
      '<div class="pstyle">' + esc((r.format || '') + (r.format ? '　｜　' : '') + (r.length || '')) + '</div>' +
      '<div class="pstyle"' + srcCls + '>来源：' + srcTag + '</div></div>' +
      '<div class="pmeta">' + info.map(esc).join('<br>') + '</div></div>' +

      (d._source === 'rule' ? '<div class="pf-warn">这份内容包没有预置平台成稿，当前展示的是工作台规则速改版（可直接编辑）。' +
        '每天 09:00 新生成的内容包会自带高质量成稿；也可以配置 API Key 后点「AI 精修」。</div>' : '') +

      '<div class="pf-block"><div class="pf-block-h">标题' +
      '<button class="btn" data-act="title">换标题</button>' +
      '<button class="btn" data-act="copytitle">复制标题</button></div>' +
      '<div class="pf-title" id="pfTitle">' + esc(currentTitle(d)) + '</div></div>' +

      '<div class="pf-block"><div class="pf-block-h">正文 / 脚本' +
      '<button class="btn" data-act="edit">编辑微调</button>' +
      '<button class="btn" data-act="reset">还原</button>' +
      '<button class="btn" data-act="copybody">复制正文</button></div>' +
      '<div class="pf-body" id="pfBody">' + esc(d.body) + '</div></div>' +

      '<div class="pf-block"><div class="pf-block-h">改编说明 · 为什么这样改</div>' +
      '<div class="pf-notes">' + (d.notes || []).map(function (n) { return '<div>' + esc(n) + '</div>'; }).join('') + '</div></div>' +

      (topics ? '<div class="pf-topics">' + topics + '</div>' : '') +

      '<div class="pf-actions">' +
      '<button class="btn primary" data-act="copyone">复制本平台完整文案</button>' +
      '<button class="btn" data-act="copyall">复制全部四平台</button>' +
      '<button class="btn" data-act="ai"' + (S.busy ? ' disabled' : '') + '>' +
      (S.busy ? 'AI 精修中…'
        : (ai ? 'AI 精修（' + esc(PROVIDERS[ai.provider].name) + '）' : 'AI 精修 · 设置 Key')) +
      '</button>' +
      '<a class="btn" href="output/' + esc(p._dir || p.date) + '/platforms.md" target="_blank">打开 platforms.md ↗</a>' +
      '</div>' +
      (S.showKey ? '<div class="pf-key">' +
        '<div class="pf-key-t">配置大模型 Key · 只保存在本机浏览器，与内容工厂共用一把</div>' +
        '<div class="pf-key-row"><select id="pfProvider">' +
        Object.keys(PROVIDERS).map(function (k) {
          return '<option value="' + k + '">' + esc(PROVIDERS[k].name) + '</option>';
        }).join('') + '</select>' +
        '<input id="pfKey" type="password" placeholder="sk-…" autocomplete="off">' +
        '<button class="btn primary" data-act="savekey">保存</button>' +
        '<button class="btn" data-act="cancelkey">取消</button></div>' +
        '<div class="pf-key-hint">没有 Key 也完全不影响使用：四平台成稿已由每日自动化写好，这里只是可选的二次润色。</div>' +
        '</div>' : '');

    S.mount.querySelectorAll('.pf-tab').forEach(function (b) {
      b.addEventListener('click', function () { S.pid = b.dataset.pid; S.variant = 0; render(); });
    });
    S.mount.querySelectorAll('[data-act]').forEach(function (b) {
      b.addEventListener('click', function () {
        var data = get(S.pid), act = b.dataset.act;
        if (act === 'copytitle') copy(currentTitle(data), LABEL[S.pid] + '标题');
        else if (act === 'copybody') copy(document.getElementById('pfBody').innerText, LABEL[S.pid] + '正文');
        else if (act === 'copyone') copy(fullText(data), LABEL[S.pid] + '完整文案');
        else if (act === 'copyall') copyAll();
        else if (act === 'title') { S.variant++; render(); toast('已换一个标题'); }
        else if (act === 'edit') {
          var el = document.getElementById('pfBody');
          var on = el.getAttribute('contenteditable') === 'true';
          el.setAttribute('contenteditable', on ? 'false' : 'true');
          b.textContent = on ? '编辑微调' : '完成编辑';
          b.classList.toggle('primary', !on);
          if (on) {
            var txt = el.innerText;
            saveOverride(S.pid, { title: document.getElementById('pfTitle').innerText, body: txt, notes: data.notes, source: 'edited' });
            render();
            toast('修改已本地保存');
          } else el.focus();
        } else if (act === 'reset') {
          try { localStorage.removeItem(key(S.pid)); } catch (e) { /* ignore */ }
          S.variant = 0; render(); toast('已还原为原始成稿');
        } else if (act === 'ai') {
          if (!aiConfig()) { S.showKey = !S.showKey; render(); return; }
          S.showKey = false; aiRefine();
        } else if (act === 'savekey') {
          var kv = (document.getElementById('pfKey').value || '').trim();
          var pv = document.getElementById('pfProvider').value;
          if (!kv) { toast('请先填入 API Key'); return; }
          saveKey(pv, kv); S.showKey = false; render(); toast('Key 已保存在本机浏览器');
        } else if (act === 'cancelkey') {
          S.showKey = false; render();
        }
      });
    });
  }

  window.HBAdapter = {
    mount: function (el, pack, helpers) {
      S.mount = el; S.pack = pack; S.helpers = helpers || {};
      S.rules = window.HB_PLATFORM_RULES || FALLBACK;
      if (ORDER.indexOf(S.pid) < 0) S.pid = 'xhs';
      S.variant = 0; render();
    },
    jump: function (pid) { if (ORDER.indexOf(pid) >= 0) { S.pid = pid; S.variant = 0; render(); } }
  };
})();
